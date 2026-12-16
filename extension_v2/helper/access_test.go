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

// The backend's account may only read: a write verb or a Secret here would widen what a leaked token can do.
func TestRoleOnlyReads(t *testing.T) {
	for _, rule := range roleRules {
		for _, verb := range rule["verbs"].([]string) {
			if verb != "get" && verb != "list" && verb != "watch" {
				t.Errorf("role grants %q", verb)
			}
		}
		for _, resource := range rule["resources"].([]string) {
			if resource == "secrets" || resource == "*" || strings.HasSuffix(resource, "/proxy") {
				t.Errorf("role grants %q", resource)
			}
		}
	}
}

func TestUnsafeContextsAreListedButNeverUsed(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config")
	os.WriteFile(path, []byte(`
current-context: cloud
contexts:
- {name: cloud, context: {cluster: c, user: plugin}}
- {name: insecure, context: {cluster: open, user: plugin}}
clusters:
- {name: c, cluster: {server: "https://example.invalid"}}
- {name: open, cluster: {server: "https://example.invalid", insecure-skip-tls-verify: true}}
users:
- {name: plugin, user: {exec: {command: "touch", args: ["/tmp/ran"]}}}
`), 0o600)
	t.Setenv("KUBECONFIG", path)

	answer := list(context.Background())
	infos := answer["contexts"].([]contextInfo)
	if len(infos) != 2 || infos[0].Usable || infos[1].Usable || infos[0].Reason == "" {
		t.Fatalf("unsafe contexts must be listed as unusable with a reason: %+v", infos)
	}
	if got := connect(context.Background(), "cloud"); got["ok"] != false {
		t.Fatalf("connect must refuse a plugin context: %v", got)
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
