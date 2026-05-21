package main

import (
	"os"
	"path/filepath"
	"testing"
)

func unsetEnv(t *testing.T, key string) {
	t.Helper()

	value, exists := os.LookupEnv(key)
	if err := os.Unsetenv(key); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if exists {
			_ = os.Setenv(key, value)
		} else {
			_ = os.Unsetenv(key)
		}
	})
}

func TestLoadDotenvFileSetsMissingValues(t *testing.T) {
	unsetEnv(t, "VSCALE_TOKEN")
	unsetEnv(t, "VSCALE_SSH_KEY_NAME")

	path := filepath.Join(t.TempDir(), ".env")
	if err := os.WriteFile(path, []byte("VSCALE_TOKEN=abc\nVSCALE_SSH_KEY_NAME=key\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	if err := loadDotenvFile(path); err != nil {
		t.Fatal(err)
	}

	if got := os.Getenv("VSCALE_TOKEN"); got != "abc" {
		t.Fatalf("VSCALE_TOKEN = %q, want abc", got)
	}
	if got := os.Getenv("VSCALE_SSH_KEY_NAME"); got != "key" {
		t.Fatalf("VSCALE_SSH_KEY_NAME = %q, want key", got)
	}
}

func TestLoadDotenvFileDoesNotOverrideExistingEnvironment(t *testing.T) {
	t.Setenv("VSCALE_TOKEN", "env")

	path := filepath.Join(t.TempDir(), ".env")
	if err := os.WriteFile(path, []byte("VSCALE_TOKEN=file\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	if err := loadDotenvFile(path); err != nil {
		t.Fatal(err)
	}

	if got := os.Getenv("VSCALE_TOKEN"); got != "env" {
		t.Fatalf("VSCALE_TOKEN = %q, want env", got)
	}
}

func TestLoadDotenvFileSupportsCommentsAndQuotes(t *testing.T) {
	unsetEnv(t, "VSCALE_TOKEN")
	unsetEnv(t, "VSCALE_SSH_KEY_NAME")

	path := filepath.Join(t.TempDir(), ".env")
	contents := []byte("# local settings\nexport VSCALE_TOKEN='abc'\nVSCALE_SSH_KEY_NAME=\"key\"\n")
	if err := os.WriteFile(path, contents, 0o600); err != nil {
		t.Fatal(err)
	}

	if err := loadDotenvFile(path); err != nil {
		t.Fatal(err)
	}

	if got := os.Getenv("VSCALE_TOKEN"); got != "abc" {
		t.Fatalf("VSCALE_TOKEN = %q, want abc", got)
	}
	if got := os.Getenv("VSCALE_SSH_KEY_NAME"); got != "key" {
		t.Fatalf("VSCALE_SSH_KEY_NAME = %q, want key", got)
	}
}

func TestLoadDotenvFileIgnoresMissingFile(t *testing.T) {
	if err := loadDotenvFile(filepath.Join(t.TempDir(), ".env")); err != nil {
		t.Fatal(err)
	}
}

func TestDefaultFalsePositiveFileIsLocalProjectState(t *testing.T) {
	if got := defaultFalsePositiveFile(); got != "false-positive.txt" {
		t.Fatalf("defaultFalsePositiveFile() = %q, want false-positive.txt", got)
	}
}
