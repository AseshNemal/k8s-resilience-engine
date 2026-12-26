package main

// Reading the user's kubeconfig files: every context, and the connection of one of them.
//
// TLS is always verified; insecure-skip-tls-verify, proxy-url, basic authentication and the removed auth-provider
// are refused, as in the backend (integrations/kubernetes/kubeconfig.py). A context that uses one is listed with the
// reason. A login program (exec) runs only when the user approved it (plugin.go); the backend never runs one.

import (
	"encoding/base64"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"

	"go.yaml.in/yaml/v3"
)

const maxKubeconfigBytes = 1 << 20

type named[T any] struct {
	Name  string `yaml:"name"`
	Value T      `yaml:",inline"`
}

type kubeContext struct {
	Context struct {
		Cluster string `yaml:"cluster"`
		User    string `yaml:"user"`
	} `yaml:"context"`
}

type kubeCluster struct {
	Cluster map[string]any `yaml:"cluster"`
}

type kubeUser struct {
	User map[string]any `yaml:"user"`
}

type kubeconfigFile struct {
	CurrentContext string               `yaml:"current-context"`
	Contexts       []named[kubeContext] `yaml:"contexts"`
	Clusters       []named[kubeCluster] `yaml:"clusters"`
	Users          []named[kubeUser]    `yaml:"users"`
	dir            string               // relative file paths resolve against the file's own folder
	clusterDir     map[string]string
	userDir        map[string]string
}

// Connection is what the helper needs to call one cluster's API server as the user.
type Connection struct {
	Server        string
	TLSServerName string
	CAData        []byte
	CertData      []byte
	KeyData       []byte
	Token         string
	Plugin        *loginPlugin // set when signing in needs a login program; the credential is empty until it has run
}

// kubeconfigPaths follows kubectl: the KUBECONFIG list, else ~/.kube/config.
func kubeconfigPaths() []string {
	if value := os.Getenv("KUBECONFIG"); value != "" {
		var paths []string
		for _, p := range filepath.SplitList(value) {
			if p != "" {
				paths = append(paths, p)
			}
		}
		return paths
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return nil
	}
	return []string{filepath.Join(home, ".kube", "config")}
}

// loadKubeconfig merges the files as kubectl does: the first file that defines a name wins.
func loadKubeconfig(paths []string) (*kubeconfigFile, error) {
	merged := &kubeconfigFile{clusterDir: map[string]string{}, userDir: map[string]string{}}
	seen := map[string]bool{}
	read := 0
	for _, path := range paths {
		data, err := os.ReadFile(path)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, fmt.Errorf("cannot read %s", path)
		}
		if len(data) > maxKubeconfigBytes {
			return nil, fmt.Errorf("%s is too large", path)
		}
		var file kubeconfigFile
		if err := yaml.Unmarshal(data, &file); err != nil {
			return nil, fmt.Errorf("%s is not valid YAML", path)
		}
		read++
		dir := filepath.Dir(path)
		if merged.CurrentContext == "" {
			merged.CurrentContext = file.CurrentContext
		}
		for _, c := range file.Contexts {
			if !seen["context/"+c.Name] {
				seen["context/"+c.Name] = true
				merged.Contexts = append(merged.Contexts, c)
			}
		}
		for _, c := range file.Clusters {
			if !seen["cluster/"+c.Name] {
				seen["cluster/"+c.Name] = true
				merged.Clusters = append(merged.Clusters, c)
				merged.clusterDir[c.Name] = dir
			}
		}
		for _, u := range file.Users {
			if !seen["user/"+u.Name] {
				seen["user/"+u.Name] = true
				merged.Users = append(merged.Users, u)
				merged.userDir[u.Name] = dir
			}
		}
	}
	if read == 0 {
		return nil, errors.New("no kubeconfig file was found")
	}
	return merged, nil
}

func (k *kubeconfigFile) lookup(contextName string) (cluster, user map[string]any, clusterDir, userDir string, err error) {
	var ctx *kubeContext
	for i := range k.Contexts {
		if k.Contexts[i].Name == contextName {
			ctx = &k.Contexts[i].Value
		}
	}
	if ctx == nil {
		return nil, nil, "", "", fmt.Errorf("no context named %q", contextName)
	}
	for _, c := range k.Clusters {
		if c.Name == ctx.Context.Cluster {
			cluster = c.Value.Cluster
		}
	}
	if cluster == nil {
		return nil, nil, "", "", errors.New("the context names a cluster that is not defined")
	}
	user = map[string]any{}
	if ctx.Context.User != "" {
		found := false
		for _, u := range k.Users {
			if u.Name == ctx.Context.User {
				user, found = u.Value.User, true
			}
		}
		if !found {
			return nil, nil, "", "", errors.New("the context names a user that is not defined")
		}
		if user == nil {
			user = map[string]any{}
		}
	}
	return cluster, user, k.clusterDir[ctx.Context.Cluster], k.userDir[ctx.Context.User], nil
}

func text(m map[string]any, key string) string {
	if v, ok := m[key].(string); ok {
		return v
	}
	return ""
}

func set(m map[string]any, key string) bool {
	v, ok := m[key]
	return ok && v != nil && v != false && v != ""
}

// authKind names how the context logs in, for the list shown to the user.
func authKind(user map[string]any) string {
	switch {
	case set(user, "exec") || set(user, "auth-provider"):
		return "login program"
	case set(user, "client-certificate-data") || set(user, "client-certificate"):
		return "certificate"
	case set(user, "token") || set(user, "tokenFile"):
		return "token"
	case set(user, "username") || set(user, "password"):
		return "password"
	}
	return "none"
}

// refusal says why a context cannot be used, or "" when it can.
func refusal(cluster, user map[string]any) string {
	server := text(cluster, "server")
	parsed, err := url.Parse(server)
	switch {
	case err != nil || parsed.Scheme != "https" || parsed.Hostname() == "":
		return "the cluster has no https API server address"
	case parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "":
		return "the API server address contains credentials, a query or a fragment"
	case set(cluster, "insecure-skip-tls-verify"):
		return "it turns off TLS verification (insecure-skip-tls-verify)"
	case set(cluster, "proxy-url"):
		return "it uses a proxy (proxy-url), which is not supported"
	case set(user, "auth-provider"):
		return "it signs in the old way (auth-provider); create the kubeconfig entry again with your cloud's tool"
	case set(user, "username") || set(user, "password"):
		return "it uses basic authentication, which is not supported"
	}
	return ""
}

func readBytes(m map[string]any, dataKey, fileKey, dir, what string) ([]byte, error) {
	if dataKey != "" && text(m, dataKey) != "" {
		data, err := base64.StdEncoding.DecodeString(text(m, dataKey))
		if err != nil {
			return nil, fmt.Errorf("the %s is not valid base64", what)
		}
		return data, nil
	}
	if path := text(m, fileKey); path != "" {
		if strings.HasPrefix(path, "~/") {
			if home, err := os.UserHomeDir(); err == nil {
				path = filepath.Join(home, path[2:])
			}
		}
		if !filepath.IsAbs(path) {
			path = filepath.Join(dir, path)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return nil, fmt.Errorf("the %s file cannot be read", what)
		}
		return data, nil
	}
	return nil, nil
}

// connection resolves one context into what is needed to call its API server.
func (k *kubeconfigFile) connection(contextName string) (*Connection, error) {
	cluster, user, clusterDir, userDir, err := k.lookup(contextName)
	if err != nil {
		return nil, err
	}
	if reason := refusal(cluster, user); reason != "" {
		return nil, errors.New("this context cannot be used: " + reason)
	}
	c := &Connection{Server: strings.TrimRight(text(cluster, "server"), "/"), TLSServerName: text(cluster, "tls-server-name")}
	if c.CAData, err = readBytes(cluster, "certificate-authority-data", "certificate-authority", clusterDir, "certificate authority"); err != nil {
		return nil, err
	}
	if c.Plugin, err = pluginOf(user, userDir); err != nil {
		return nil, err
	}
	if c.Plugin != nil {
		return c, nil
	}
	if c.CertData, err = readBytes(user, "client-certificate-data", "client-certificate", userDir, "client certificate"); err != nil {
		return nil, err
	}
	if c.KeyData, err = readBytes(user, "client-key-data", "client-key", userDir, "client key"); err != nil {
		return nil, err
	}
	c.Token = text(user, "token")
	if c.Token == "" {
		token, err := readBytes(user, "", "tokenFile", userDir, "token")
		if err != nil {
			return nil, err
		}
		c.Token = strings.TrimSpace(string(token))
	}
	return c, nil
}
