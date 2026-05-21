package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strings"
	"time"
)

const (
	baseURL      = "https://api.vscale.io/v1"
	pollInterval = 5 * time.Second
	pollTimeout  = 5 * time.Minute
	// API rate limit: back off on 429
	rateLimitBackoff = 10 * time.Second
)

func loadDotenvFile(path string) error {
	f, err := os.Open(path)
	if err != nil {
		if os.IsNotExist(err) {
			return nil
		}
		return fmt.Errorf("open %s: %w", path, err)
	}
	defer f.Close()

	scanner := bufio.NewScanner(f)
	lineNumber := 0
	for scanner.Scan() {
		lineNumber++
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}

		line = strings.TrimSpace(strings.TrimPrefix(line, "export "))
		key, value, ok := strings.Cut(line, "=")
		if !ok {
			return fmt.Errorf("%s:%d: expected KEY=VALUE", path, lineNumber)
		}

		key = strings.TrimSpace(key)
		if !isEnvKey(key) {
			return fmt.Errorf("%s:%d: invalid environment key %q", path, lineNumber, key)
		}

		value = strings.TrimSpace(value)
		if len(value) >= 2 {
			quote := value[0]
			if (quote == '\'' || quote == '"') && value[len(value)-1] == quote {
				value = value[1 : len(value)-1]
			}
		}

		if _, exists := os.LookupEnv(key); !exists {
			if err := os.Setenv(key, value); err != nil {
				return fmt.Errorf("%s:%d: set %s: %w", path, lineNumber, key, err)
			}
		}
	}

	if err := scanner.Err(); err != nil {
		return fmt.Errorf("read %s: %w", path, err)
	}

	return nil
}

func isEnvKey(key string) bool {
	if key == "" {
		return false
	}
	for i, r := range key {
		if r == '_' || ('A' <= r && r <= 'Z') || ('a' <= r && r <= 'z') {
			continue
		}
		if i > 0 && '0' <= r && r <= '9' {
			continue
		}
		return false
	}
	return true
}

func defaultFalsePositiveFile() string {
	return "false-positive.txt"
}

// --- API types ---

type PublicAddress struct {
	Address string `json:"address"`
	Netmask string `json:"netmask"`
	Gateway string `json:"gateway"`
}

type Scalet struct {
	CTID          int           `json:"ctid"`
	Name          string        `json:"name"`
	Status        string        `json:"status"`
	Locked        bool          `json:"locked"`
	Active        bool          `json:"active"`
	PublicAddress PublicAddress `json:"public_address"`
}

type CreateRequest struct {
	MakeFrom string `json:"make_from"`
	RPlan    string `json:"rplan"`
	DoStart  bool   `json:"do_start"`
	Name     string `json:"name"`
	Location string `json:"location"`
	Keys     []int  `json:"keys"`
}

type SSHKey struct {
	ID   int    `json:"id"`
	Name string `json:"name"`
}

// --- Whitelist types ---

type Whitelist struct {
	// prefixes: first 3 octets, e.g. "95.213.191"
	prefixes map[string]struct{}
	// CIDR networks
	networks []*net.IPNet
	// exact IPs that should be rejected even if they match the whitelist
	falsePositives map[string]struct{}
}

func loadWhitelist(ipFile, cidrFile, falsePositiveFile string) (*Whitelist, error) {
	wl := &Whitelist{
		prefixes:       make(map[string]struct{}),
		falsePositives: make(map[string]struct{}),
	}

	// Load IP whitelist (match first 3 octets)
	if ipFile != "" {
		f, err := os.Open(ipFile)
		if err != nil {
			return nil, fmt.Errorf("open ip whitelist: %w", err)
		}
		defer f.Close()
		scanner := bufio.NewScanner(f)
		for scanner.Scan() {
			line := strings.TrimSpace(scanner.Text())
			if line == "" || strings.HasPrefix(line, "#") {
				continue
			}
			parts := strings.Split(line, ".")
			if len(parts) != 4 {
				log.Printf("warning: skipping invalid IP line: %q", line)
				continue
			}
			prefix := strings.Join(parts[:3], ".")
			wl.prefixes[prefix] = struct{}{}
		}
		if err := scanner.Err(); err != nil {
			return nil, fmt.Errorf("read ip whitelist: %w", err)
		}
		log.Printf("Loaded %d IP prefixes from %s", len(wl.prefixes), ipFile)
	}

	// Load CIDR whitelist
	if cidrFile != "" {
		f, err := os.Open(cidrFile)
		if err != nil {
			return nil, fmt.Errorf("open cidr whitelist: %w", err)
		}
		defer f.Close()
		scanner := bufio.NewScanner(f)
		for scanner.Scan() {
			line := strings.TrimSpace(scanner.Text())
			if line == "" || strings.HasPrefix(line, "#") {
				continue
			}
			_, network, err := net.ParseCIDR(line)
			if err != nil {
				log.Printf("warning: skipping invalid CIDR line: %q: %v", line, err)
				continue
			}
			wl.networks = append(wl.networks, network)
		}
		if err := scanner.Err(); err != nil {
			return nil, fmt.Errorf("read cidr whitelist: %w", err)
		}
		log.Printf("Loaded %d CIDR networks from %s", len(wl.networks), cidrFile)
	}

	// Load known bad IPs that should be skipped even if they match the whitelist.
	if falsePositiveFile != "" {
		f, err := os.Open(falsePositiveFile)
		if err != nil {
			if os.IsNotExist(err) {
				log.Printf("False-positive list %s not found, continuing without it", falsePositiveFile)
			} else {
				return nil, fmt.Errorf("open false-positive list: %w", err)
			}
		} else {
			defer f.Close()
			scanner := bufio.NewScanner(f)
			for scanner.Scan() {
				line := strings.TrimSpace(scanner.Text())
				if line == "" || strings.HasPrefix(line, "#") {
					continue
				}
				ip := net.ParseIP(line)
				if ip == nil {
					log.Printf("warning: skipping invalid false-positive IP line: %q", line)
					continue
				}
				wl.falsePositives[ip.String()] = struct{}{}
			}
			if err := scanner.Err(); err != nil {
				return nil, fmt.Errorf("read false-positive list: %w", err)
			}
			log.Printf("Loaded %d false-positive IPs from %s", len(wl.falsePositives), falsePositiveFile)
		}
	}

	return wl, nil
}

// Matches returns true if the given IP string matches any whitelist entry.
func (wl *Whitelist) Matches(ipStr string) bool {
	ip := net.ParseIP(ipStr)
	if ip != nil {
		if _, blocked := wl.falsePositives[ip.String()]; blocked {
			return false
		}
	}

	// Check prefix (first 3 octets)
	parts := strings.Split(ipStr, ".")
	if len(parts) == 4 {
		prefix := strings.Join(parts[:3], ".")
		if _, ok := wl.prefixes[prefix]; ok {
			return true
		}
	}

	// Check CIDR
	if ip != nil {
		for _, network := range wl.networks {
			if network.Contains(ip) {
				return true
			}
		}
	}

	return false
}

// --- API client ---

type Client struct {
	token      string
	httpClient *http.Client
}

func NewClient(token string) *Client {
	return &Client{
		token:      token,
		httpClient: &http.Client{Timeout: 30 * time.Second},
	}
}

func (c *Client) do(method, path string, body interface{}) (*http.Response, error) {
	var bodyBytes []byte
	if body != nil {
		var err error
		bodyBytes, err = json.Marshal(body)
		if err != nil {
			return nil, err
		}
	}

	newReq := func() (*http.Request, error) {
		var r io.Reader
		if bodyBytes != nil {
			r = bytes.NewReader(bodyBytes)
		}
		req, err := http.NewRequest(method, baseURL+path, r)
		if err != nil {
			return nil, err
		}
		req.Header.Set("X-Token", c.token)
		req.Header.Set("Content-Type", "application/json;charset=UTF-8")
		return req, nil
	}

	for {
		req, err := newReq()
		if err != nil {
			return nil, err
		}
		resp, err := c.httpClient.Do(req)
		if err != nil {
			return nil, err
		}
		if resp.StatusCode == http.StatusTooManyRequests {
			resp.Body.Close()
			log.Printf("Rate limited (429), backing off %s...", rateLimitBackoff)
			time.Sleep(rateLimitBackoff)
			continue
		}
		return resp, nil
	}
}

func (c *Client) CreateScalet(req CreateRequest) (*Scalet, error) {
	resp, err := c.do("POST", "/scalets", req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusCreated {
		data, _ := io.ReadAll(resp.Body)
		return nil, fmt.Errorf("create scalet: HTTP %d: %s", resp.StatusCode, string(data))
	}
	var s Scalet
	if err := json.NewDecoder(resp.Body).Decode(&s); err != nil {
		return nil, fmt.Errorf("decode create response: %w", err)
	}
	return &s, nil
}

func (c *Client) GetScalet(ctid int) (*Scalet, error) {
	resp, err := c.do("GET", fmt.Sprintf("/scalets/%d", ctid), nil)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		data, _ := io.ReadAll(resp.Body)
		return nil, fmt.Errorf("get scalet: HTTP %d: %s", resp.StatusCode, string(data))
	}
	var s Scalet
	if err := json.NewDecoder(resp.Body).Decode(&s); err != nil {
		return nil, fmt.Errorf("decode get response: %w", err)
	}
	return &s, nil
}

func (c *Client) GetSSHKeyID(name string) (int, error) {
	resp, err := c.do("GET", "/sshkeys", nil)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		data, _ := io.ReadAll(resp.Body)
		return 0, fmt.Errorf("list sshkeys: HTTP %d: %s", resp.StatusCode, string(data))
	}
	var keys []SSHKey
	if err := json.NewDecoder(resp.Body).Decode(&keys); err != nil {
		return 0, fmt.Errorf("decode sshkeys: %w", err)
	}
	for _, k := range keys {
		if k.Name == name {
			return k.ID, nil
		}
	}
	return 0, fmt.Errorf("ssh key %q not found", name)
}

func (c *Client) DeleteScalet(ctid int) error {
	resp, err := c.do("DELETE", fmt.Sprintf("/scalets/%d", ctid), nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		data, _ := io.ReadAll(resp.Body)
		return fmt.Errorf("delete scalet: HTTP %d: %s", resp.StatusCode, string(data))
	}
	return nil
}

// WaitForIP polls until the scalet has a public IP or timeout.
func (c *Client) WaitForIP(ctid int) (string, error) {
	deadline := time.Now().Add(pollTimeout)
	for time.Now().Before(deadline) {
		s, err := c.GetScalet(ctid)
		if err != nil {
			return "", err
		}
		if s.PublicAddress.Address != "" {
			return s.PublicAddress.Address, nil
		}
		log.Printf("Scalet %d status=%q, waiting for IP...", ctid, s.Status)
		time.Sleep(pollInterval)
	}
	return "", fmt.Errorf("timeout waiting for IP on scalet %d", ctid)
}

// --- Main loop ---

func run(token string, wl *Whitelist, createReq CreateRequest, maxAttempts int) (string, int, error) {
	client := NewClient(token)

	for attempt := 1; maxAttempts == 0 || attempt <= maxAttempts; attempt++ {
		log.Printf("=== Attempt %d: creating scalet...", attempt)

		scalet, err := client.CreateScalet(createReq)
		if err != nil {
			return "", 0, fmt.Errorf("attempt %d: %w", attempt, err)
		}
		log.Printf("Created scalet ctid=%d, waiting for IP...", scalet.CTID)

		ip, err := client.WaitForIP(scalet.CTID)
		if err != nil {
			log.Printf("Error waiting for IP on ctid=%d: %v — deleting...", scalet.CTID, err)
			if delErr := client.DeleteScalet(scalet.CTID); delErr != nil {
				log.Printf("Warning: failed to delete scalet %d: %v", scalet.CTID, delErr)
			}
			return "", 0, err
		}

		log.Printf("Scalet %d got IP: %s", scalet.CTID, ip)

		if wl.Matches(ip) {
			log.Printf("✓ IP %s matches whitelist — keeping scalet %d", ip, scalet.CTID)
			return ip, scalet.CTID, nil
		}

		log.Printf("✗ IP %s does not match whitelist — deleting scalet %d...", ip, scalet.CTID)
		if err := client.DeleteScalet(scalet.CTID); err != nil {
			log.Printf("Warning: failed to delete scalet %d: %v", scalet.CTID, err)
		} else {
			log.Printf("Deleted scalet %d", scalet.CTID)
		}
	}

	return "", 0, fmt.Errorf("exhausted %d attempts without finding a whitelisted IP", maxAttempts)
}

func main() {
	if err := loadDotenvFile(".env"); err != nil {
		log.Fatalf("Failed to load .env: %v", err)
	}

	token := flag.String("token", os.Getenv("VSCALE_TOKEN"), "vscale API token (or set VSCALE_TOKEN env)")
	ipFile := flag.String("ipwhitelist", "../russia-mobile-internet-whitelist/ipwhitelist.txt", "path to IP whitelist file (first 3 octets matched)")
	cidrFile := flag.String("cidrwhitelist", "../russia-mobile-internet-whitelist/cidrwhitelist.txt", "path to CIDR whitelist file")
	falsePositiveFile := flag.String("false-positive", defaultFalsePositiveFile(), "path to local exact IPs that should be skipped even if they match the whitelist")
	makeFrom := flag.String("image", "ubuntu_22.04_64_001_master", "OS image ID")
	rplan := flag.String("rplan", "small", "server plan (small/medium/large/huge/monster)")
	location := flag.String("location", "spb0", "datacenter location")
	name := flag.String("name", "relay", "server name prefix")
	sshKeyName := flag.String("ssh-key", os.Getenv("VSCALE_SSH_KEY_NAME"), "VScale SSH key name to inject into the VM; can also be set with VSCALE_SSH_KEY_NAME")
	maxAttempts := flag.Int("max-attempts", 0, "max attempts (0 = unlimited)")
	flag.Parse()

	if *token == "" {
		log.Fatal("API token required: use -token flag or VSCALE_TOKEN env variable")
	}

	if strings.TrimSpace(*sshKeyName) == "" {
		log.Fatal("SSH key name is required: pass -ssh-key or set VSCALE_SSH_KEY_NAME")
	}

	wl, err := loadWhitelist(*ipFile, *cidrFile, *falsePositiveFile)
	if err != nil {
		log.Fatalf("Failed to load whitelists: %v", err)
	}

	if len(wl.prefixes) == 0 && len(wl.networks) == 0 {
		log.Fatal("Whitelist is empty — nothing would ever match")
	}

	client := NewClient(*token)
	keyID, err := client.GetSSHKeyID(*sshKeyName)
	if err != nil {
		log.Fatalf("Failed to find SSH key %q: %v", *sshKeyName, err)
	}
	log.Printf("Using SSH key %q (id=%d)", *sshKeyName, keyID)

	createReq := CreateRequest{
		MakeFrom: *makeFrom,
		RPlan:    *rplan,
		DoStart:  true,
		Name:     *name,
		Location: *location,
		Keys:     []int{keyID},
	}

	ip, ctid, err := run(*token, wl, createReq, *maxAttempts)
	if err != nil {
		log.Fatalf("Failed: %v", err)
	}

	fmt.Printf("\nSuccess! Scalet ctid=%d has whitelisted IP: %s\n", ctid, ip)
}
