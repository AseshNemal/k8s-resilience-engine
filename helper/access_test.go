package main

import (
	"context"
	"encoding/pem"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Full access is a recorded decision (2026-12-18); a quiet change to the role, either way, must be deliberate.
func TestRoleIsTheApprovedFullAccess(t *testing.T) {
	if len(roleRules) != 2 || roleRules[0]["resources"].([]string)[0] != "*" || roleRules[0]["verbs"].([]string)[0] != "*" ||
		roleRules[1]["nonResourceURLs"].([]string)[0] != "*" {
		t.Errorf("role is %v", roleRules)
	}
}

func TestUnsafeContextsAreListedButNeverUsed(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config")
	os.WriteFile(path, []byte(`
contexts:
- {name: old, context: {cluster: c, user: provider}}
- {name: insecure, context: {cluster: open, user: provider}}
- {name: terminal, context: {cluster: c, user: terminal}}
clusters:
- {name: c, cluster: {server: "https://example.invalid"}}
- {name: open, cluster: {server: "https://example.invalid", insecure-skip-tls-verify: true}}
users:
- {name: provider, user: {auth-provider: {name: gcp}}}
- {name: terminal, user: {exec: {apiVersion: client.authentication.k8s.io/v1, command: login, interactiveMode: Always}}}
`), 0o600)
	t.Setenv("KUBECONFIG", path)
	for _, info := range list(context.Background())["contexts"].([]contextInfo) {
		if info.Usable || info.Reason == "" {
			t.Errorf("must be listed as unusable with a reason: %+v", info)
		}
		if got := connect(context.Background(), info.Name, ""); got["ok"] != false {
			t.Errorf("connect must refuse %s: %v", info.Name, got)
		}
	}
}

// Connecting creates the account and hands on only its token: the user's own credential stays here.
func TestConnectHandsOnOnlyTheAccountToken(t *testing.T) {
	var calls []string
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		calls = append(calls, r.Method+" "+r.URL.Path+" "+r.Header.Get("Content-Type"))
		if strings.HasSuffix(r.URL.Path, "/token") {
			io.WriteString(w, `{"status":{"token":"account-token","expirationTimestamp":"2030-01-01T00:00:00Z"}}`)
			return
		}
		w.Write(body)
	}))
	defer server.Close()

	ca := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw})
	user := &Connection{Server: server.URL, CAData: ca, Token: "users-own-admin-token"}
	client, err := newAPIClient(user, requestTimeout)
	if err != nil {
		t.Fatal(err)
	}
	token, _, err := grantAccess(context.Background(), client)
	if err != nil {
		t.Fatal(err)
	}
	if len(calls) != 5 || !strings.Contains(calls[2], "clusterroles/resilience-v2-reader application/apply-patch+yaml") {
		t.Fatalf("unexpected calls: %v", calls)
	}
	kubeconfig, _ := backendKubeconfig("dev", user, token)
	if !strings.Contains(kubeconfig, "account-token") || strings.Contains(kubeconfig, "users-own-admin-token") {
		t.Fatalf("the backend kubeconfig must carry the account token only:\n%s", kubeconfig)
	}
}
