package main

import (
	"context"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The test binary plays the login program when PLAY_PLUGIN is set, so the test runs the same on every OS.
func TestMain(m *testing.M) {
	mode := os.Getenv("PLAY_PLUGIN")
	if mode == "" {
		os.Exit(m.Run())
	}
	os.WriteFile(os.Getenv("PLAY_MARK"), []byte(os.Getenv("KUBERNETES_EXEC_INFO")), 0o600)
	if mode == "fail" {
		fmt.Print("printed-secret")
		fmt.Fprint(os.Stderr, "run the login command first")
		os.Exit(1)
	}
	fmt.Print(`{"apiVersion":"client.authentication.k8s.io/v1beta1","kind":"ExecCredential","status":{"token":"cloud-token"}}`)
}

func TestLoginProgramRunsOnlyWhenApproved(t *testing.T) {
	var used []string
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/version" {
			used = append(used, r.Header.Get("Authorization"))
		}
		io.WriteString(w, `{"status":{"token":"account-token","expirationTimestamp":"2030-01-01T00:00:00Z"}}`)
	}))
	defer server.Close()
	folder := t.TempDir()
	mark, path := filepath.Join(folder, "ran"), filepath.Join(folder, "config")
	write := func(mode string) {
		program, _ := os.Executable()
		config, _ := json.Marshal(map[string]any{
			"contexts": []any{map[string]any{"name": "cloud", "context": map[string]any{"cluster": "c", "user": "u"}}},
			"clusters": []any{map[string]any{"name": "c", "cluster": map[string]any{"server": server.URL,
				"certificate-authority-data": pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw})}}},
			"users": []any{map[string]any{"name": "u", "user": map[string]any{"exec": map[string]any{
				"apiVersion": "client.authentication.k8s.io/v1beta1", "command": program, "args": []string{"get-token"}, "provideClusterInfo": true,
				"env": []any{map[string]any{"name": "PLAY_PLUGIN", "value": mode}, map[string]any{"name": "PLAY_MARK", "value": mark}}}}}},
		})
		os.WriteFile(path, config, 0o600)
	}
	write("ok")
	t.Setenv("KUBECONFIG", path)
	ctx := context.Background()

	info := list(ctx)["contexts"].([]contextInfo)[0]
	if !info.Usable || info.Plugin == nil || !strings.Contains(info.Plugin.Command, "get-token") || info.Reachable == nil || !*info.Reachable {
		t.Fatalf("the program must be shown before it runs: %+v", info)
	}
	if got := connect(ctx, "cloud", ""); got["ok"] != false {
		t.Fatalf("connected without approval: %v", got)
	}
	write("fail") // the file changed after the user approved the command
	if got := connect(ctx, "cloud", info.Plugin.ID); got["ok"] != false {
		t.Fatalf("ran a command that was not approved: %v", got)
	}
	if _, err := os.Stat(mark); err == nil || len(used) != 0 {
		t.Fatal("the login program ran, or the cluster was written to, without approval")
	}

	changed := list(ctx)["contexts"].([]contextInfo)[0]
	got := connect(ctx, "cloud", changed.Plugin.ID)
	if text := fmt.Sprint(got["error"]); !strings.Contains(text, "run the login command first") || strings.Contains(text, "printed-secret") {
		t.Fatalf("a failure must say what the program said, and nothing it printed as a credential: %v", got)
	}

	write("ok")
	got = connect(ctx, "cloud", info.Plugin.ID)
	if got["ok"] != true || len(used) != 5 || used[0] != "Bearer cloud-token" {
		t.Fatalf("approved, but not connected as the user: %v %v", got, used)
	}
	if k := got["kubeconfig"].(string); strings.Contains(k, "cloud-token") || strings.Contains(k, "get-token") || !strings.Contains(k, "account-token") {
		t.Fatalf("only the account token may leave this computer:\n%s", k)
	}
	if given, _ := os.ReadFile(mark); !strings.Contains(string(given), server.URL) {
		t.Fatalf("the program was not told the cluster: %s", given)
	}
}
