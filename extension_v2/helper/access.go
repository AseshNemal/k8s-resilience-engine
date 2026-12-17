package main

// Giving the v2 backend its own read-only account in the cluster the user chose.
//
// The helper calls the API server as the user (their kubeconfig credential stays on this computer) to
// create a namespace, a ServiceAccount, a ClusterRole and its binding, then requests a token for the
// ServiceAccount. Only that token leaves this computer, inside a kubeconfig for the backend.
// Server-side apply makes connecting again update the objects in place instead of failing.

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"time"

	"go.yaml.in/yaml/v3"
)

const (
	namespace      = "resilience-v2"
	accountName    = "resilience-v2-reader"
	fieldManager   = "resilience-v2-helper"
	tokenLifetime  = 7 * 24 * time.Hour
	requestTimeout = 10 * time.Second
)

// roleRules is the whole of the backend's access: the reads the engine needs, nothing else.
// Widening it (for example patch on deployments, for Apply) is a decision for the user, made here only.
var roleRules = []map[string]any{
	{"apiGroups": []string{""}, "resources": []string{"nodes", "pods", "services", "namespaces"}, "verbs": []string{"get", "list", "watch"}},
	{"apiGroups": []string{"apps"}, "resources": []string{"deployments", "replicasets"}, "verbs": []string{"get", "list", "watch"}},
	// Stage 5 feasibility, developer-approved 2026-12-17: autoscaler bounds, disruption budgets, quota left and
	// volume access modes. LimitRange is not needed: admission writes its defaults into each pod's requests.
	{"apiGroups": []string{""}, "resources": []string{"resourcequotas", "persistentvolumeclaims"}, "verbs": []string{"get", "list", "watch"}},
	{"apiGroups": []string{"autoscaling"}, "resources": []string{"horizontalpodautoscalers"}, "verbs": []string{"get", "list", "watch"}},
	{"apiGroups": []string{"policy"}, "resources": []string{"poddisruptionbudgets"}, "verbs": []string{"get", "list", "watch"}},
	// CPU and memory from metrics-server. Never nodes/proxy: that reaches the whole kubelet API, not only statistics.
	{"apiGroups": []string{"metrics.k8s.io"}, "resources": []string{"nodes", "pods"}, "verbs": []string{"get", "list"}},
}

type apiClient struct {
	server string
	token  string
	http   *http.Client
}

func newAPIClient(c *Connection, timeout time.Duration) (*apiClient, error) {
	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS13, ServerName: c.TLSServerName}
	if len(c.CAData) > 0 {
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(c.CAData) {
			return nil, errors.New("the certificate authority is not valid PEM")
		}
		tlsConfig.RootCAs = pool
	}
	if len(c.CertData) > 0 || len(c.KeyData) > 0 {
		pair, err := tls.X509KeyPair(c.CertData, c.KeyData)
		if err != nil {
			return nil, errors.New("the client certificate or key is not valid")
		}
		tlsConfig.Certificates = []tls.Certificate{pair}
	}
	// Proxy is nil on purpose: the credential goes to the API server only, never through a proxy.
	transport := &http.Transport{TLSClientConfig: tlsConfig, Proxy: nil}
	return &apiClient{server: c.Server, token: c.Token, http: &http.Client{Transport: transport, Timeout: timeout}}, nil
}

func (a *apiClient) do(ctx context.Context, method, path, contentType string, body any) ([]byte, int, error) {
	var reader io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return nil, 0, err
		}
		reader = bytes.NewReader(data)
	}
	request, err := http.NewRequestWithContext(ctx, method, a.server+path, reader)
	if err != nil {
		return nil, 0, err
	}
	request.Header.Set("Accept", "application/json")
	if contentType != "" {
		request.Header.Set("Content-Type", contentType)
	}
	if a.token != "" {
		request.Header.Set("Authorization", "Bearer "+a.token)
	}
	response, err := a.http.Do(request)
	if err != nil {
		return nil, 0, err
	}
	defer response.Body.Close()
	data, err := io.ReadAll(io.LimitReader(response.Body, 1<<20))
	return data, response.StatusCode, err
}

// apiMessage is the Kubernetes Status message of a failed request, for the error shown to the user.
func apiMessage(data []byte, status int) string {
	var s struct {
		Message string `json:"message"`
	}
	if json.Unmarshal(data, &s) == nil && s.Message != "" {
		return s.Message
	}
	return fmt.Sprintf("HTTP %d", status)
}

// manifests are the objects the backend's account is made of.
func manifests() []struct {
	path   string
	object map[string]any
} {
	labels := map[string]string{"app.kubernetes.io/managed-by": fieldManager}
	meta := func(name, ns string) map[string]any {
		m := map[string]any{"name": name, "labels": labels}
		if ns != "" {
			m["namespace"] = ns
		}
		return m
	}
	return []struct {
		path   string
		object map[string]any
	}{
		{"/api/v1/namespaces/" + namespace,
			map[string]any{"apiVersion": "v1", "kind": "Namespace", "metadata": meta(namespace, "")}},
		{"/api/v1/namespaces/" + namespace + "/serviceaccounts/" + accountName,
			map[string]any{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta(accountName, namespace)}},
		{"/apis/rbac.authorization.k8s.io/v1/clusterroles/" + accountName,
			map[string]any{"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole", "metadata": meta(accountName, ""), "rules": roleRules}},
		{"/apis/rbac.authorization.k8s.io/v1/clusterrolebindings/" + accountName,
			map[string]any{"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": meta(accountName, ""),
				"roleRef":  map[string]any{"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": accountName},
				"subjects": []map[string]any{{"kind": "ServiceAccount", "name": accountName, "namespace": namespace}}}},
	}
}

// grantAccess creates or updates the account and returns a token for it with its expiry.
func grantAccess(ctx context.Context, a *apiClient) (string, time.Time, error) {
	query := "?" + url.Values{"fieldManager": {fieldManager}, "force": {"true"}}.Encode()
	for _, m := range manifests() {
		data, status, err := a.do(ctx, http.MethodPatch, m.path+query, "application/apply-patch+yaml", m.object)
		if err != nil {
			return "", time.Time{}, fmt.Errorf("the cluster did not answer: %v", err)
		}
		if status >= 300 {
			return "", time.Time{}, fmt.Errorf("creating %s %s was refused: %s", m.object["kind"], accountName, apiMessage(data, status))
		}
	}
	request := map[string]any{"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest",
		"spec": map[string]any{"expirationSeconds": int64(tokenLifetime.Seconds())}}
	data, status, err := a.do(ctx, http.MethodPost, "/api/v1/namespaces/"+namespace+"/serviceaccounts/"+accountName+"/token", "application/json", request)
	if err != nil {
		return "", time.Time{}, fmt.Errorf("the cluster did not answer: %v", err)
	}
	if status >= 300 {
		return "", time.Time{}, fmt.Errorf("the token request was refused: %s", apiMessage(data, status))
	}
	var answer struct {
		Status struct {
			Token               string    `json:"token"`
			ExpirationTimestamp time.Time `json:"expirationTimestamp"`
		} `json:"status"`
	}
	if json.Unmarshal(data, &answer) != nil || answer.Status.Token == "" {
		return "", time.Time{}, errors.New("the cluster returned no token")
	}
	return answer.Status.Token, answer.Status.ExpirationTimestamp, nil
}

// backendKubeconfig holds the account's token and the cluster's address and CA, embedded: the backend
// cannot read files on this computer.
func backendKubeconfig(contextName string, c *Connection, token string) (string, error) {
	cluster := map[string]any{"server": c.Server}
	if len(c.CAData) > 0 {
		cluster["certificate-authority-data"] = base64.StdEncoding.EncodeToString(c.CAData)
	}
	if c.TLSServerName != "" {
		cluster["tls-server-name"] = c.TLSServerName
	}
	doc := map[string]any{
		"apiVersion":      "v1",
		"kind":            "Config",
		"current-context": contextName,
		"clusters":        []map[string]any{{"name": contextName, "cluster": cluster}},
		"users":           []map[string]any{{"name": accountName, "user": map[string]any{"token": token}}},
		"contexts":        []map[string]any{{"name": contextName, "context": map[string]any{"cluster": contextName, "user": accountName}}},
	}
	data, err := yaml.Marshal(doc)
	return string(data), err
}

// reachable reports whether the API server answers at all. Any HTTP answer counts, even 401 or 403.
func reachable(ctx context.Context, c *Connection) bool {
	a, err := newAPIClient(c, 2*time.Second)
	if err != nil {
		return false
	}
	_, status, err := a.do(ctx, http.MethodGet, "/version", "", nil)
	return err == nil && status > 0
}
