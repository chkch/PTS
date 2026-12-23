package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func fixture(t *testing.T) (string, map[string]any) {
	t.Helper()
	root := t.TempDir()
	key := filepath.Join(root, "private.key")
	if err := os.WriteFile(key, []byte("synthetic-private-key"), 0600); err != nil {
		t.Fatal(err)
	}
	return filepath.Join(root, "config.json"), map[string]any{
		"node_id": "n", "node_name": "node", "gateway": "127.0.0.1:50051", "server_name": "localhost",
		"server_ca": filepath.Join(root, "ca.pem"), "certificate": filepath.Join(root, "cert.pem"), "key": key,
		"root": filepath.Join(root, "work"), "supervisor": filepath.Join(root, "lease-supervisor"),
		"python": filepath.Join(root, "python"), "published_http": true,
		"targets": map[string][]string{"http://example.test:8123": {"127.0.0.1:8123"}},
	}
}

func TestConfigurationRejectsAmbiguityAndInvalidEndpointPolicies(t *testing.T) {
	for _, mode := range []string{"unknown", "duplicate", "nested_duplicate", "relative", "key_mode", "port", "wildcard", "empty", "oversized", "trailing"} {
		t.Run(mode, func(t *testing.T) {
			path, config := fixture(t)
			switch mode {
			case "unknown":
				config["untrusted"] = "synthetic-private-key"
			case "relative":
				config["python"] = "python"
			case "key_mode":
				os.Chmod(config["key"].(string), 0644)
			case "port":
				config["targets"] = map[string][]string{"http://example.test:8123": {"127.0.0.1:8124"}}
			case "wildcard":
				config["targets"] = map[string][]string{"http://example.test:8123": {"0.0.0.0:8123"}}
			case "empty":
				config["targets"] = map[string][]string{}
			}
			raw, _ := json.Marshal(config)
			switch mode {
			case "duplicate":
				raw = append([]byte(`{"node_id":"other",`), raw[1:]...)
			case "nested_duplicate":
				raw = []byte(strings.Replace(string(raw), `"targets":{`, `"targets":{"http://example.test:8123":[],`, 1))
			case "oversized":
				raw = []byte(strings.Repeat(" ", 64*1024+1))
			case "trailing":
				raw = append(raw, []byte(` {}`)...)
			}
			if err := os.WriteFile(path, raw, 0600); err != nil {
				t.Fatal(err)
			}
			if _, _, err := readConfiguration(path); err != errConfiguration {
				t.Fatalf("invalid configuration accepted: %v", err)
			}
		})
	}
}

func TestConfigurationKeepsExactOriginAndEndpoints(t *testing.T) {
	path, config := fixture(t)
	raw, _ := json.Marshal(config)
	if err := os.WriteFile(path, raw, 0600); err != nil {
		t.Fatal(err)
	}
	got, targets, err := readConfiguration(path)
	if err != nil || !got.PublishedHTTP || targets["http://example.test:8123"][0].String() != "127.0.0.1:8123" {
		t.Fatal("valid configuration rejected")
	}
}
