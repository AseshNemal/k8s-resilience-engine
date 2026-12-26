package main

// Signing in through a cluster's login program (client-go credential plugin): how EKS, GKE and AKS log in.
//
// The program is named in the user's kubeconfig, so it runs only for `connect`, only on this computer, and only
// with the approval of the exact command: `list` describes it with an ID made of everything that decides what
// runs, the page shows the command, and `connect` refuses an ID that no longer matches the file. The credential
// it prints is used to create the backend's account and is never handed on.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"go.yaml.in/yaml/v3"
)

// Long enough for a login that opens the browser.
const pluginTimeout = 2 * time.Minute

type loginPlugin struct {
	APIVersion string   `yaml:"apiVersion"`
	Command    string   `yaml:"command"`
	Args       []string `yaml:"args"`
	Env        []struct {
		Name  string `yaml:"name"`
		Value string `yaml:"value"`
	} `yaml:"env"`
	InteractiveMode    string `yaml:"interactiveMode"`
	ProvideClusterInfo bool   `yaml:"provideClusterInfo"`
	dir                string // a command given as a relative path resolves against the kubeconfig's folder
}

// pluginInfo is what the page shows the user before they approve the command.
type pluginInfo struct {
	ID      string `json:"id"`
	Command string `json:"command"`
}

// pluginOf returns the user's login program, or nil without one.
func pluginOf(user map[string]any, dir string) (*loginPlugin, error) {
	if !set(user, "exec") {
		return nil, nil
	}
	data, err := yaml.Marshal(user["exec"])
	if err != nil {
		return nil, errors.New("its login program is not described correctly")
	}
	p := &loginPlugin{dir: dir}
	if yaml.Unmarshal(data, p) != nil || p.Command == "" {
		return nil, errors.New("its login program is not described correctly")
	}
	switch {
	case p.APIVersion != "client.authentication.k8s.io/v1" && p.APIVersion != "client.authentication.k8s.io/v1beta1":
		return nil, errors.New("its login program uses an outdated format; create the kubeconfig entry again with your cloud's tool")
	case p.InteractiveMode == "Always":
		return nil, errors.New("its login program needs a terminal")
	}
	return p, nil
}

func (p *loginPlugin) info() *pluginInfo {
	data, _ := json.Marshal([]any{p.APIVersion, p.Command, p.Args, p.Env, p.InteractiveMode, p.ProvideClusterInfo, p.dir})
	sum := sha256.Sum256(data)
	command := strings.Join(append([]string{p.Command}, p.Args...), " ")
	for i := len(p.Env) - 1; i >= 0; i-- {
		command = p.Env[i].Name + "=" + p.Env[i].Value + " " + command
	}
	return &pluginInfo{ID: hex.EncodeToString(sum[:]), Command: command}
}

// searchPath is PATH with the usual install folders added: an app opened from the macOS Finder or a Linux
// launcher, as Docker Desktop is, does not get the PATH of the user's terminal.
func searchPath() string {
	path := os.Getenv("PATH")
	if runtime.GOOS == "windows" {
		return path
	}
	folders := []string{path, "/opt/homebrew/bin", "/usr/local/bin", "/opt/homebrew/share/google-cloud-sdk/bin", "/usr/local/share/google-cloud-sdk/bin", "/snap/bin"}
	if home, err := os.UserHomeDir(); err == nil {
		for _, folder := range []string{"google-cloud-sdk/bin", ".local/bin", ".azure-kubelogin", "bin"} {
			folders = append(folders, filepath.Join(home, folder))
		}
	}
	return strings.Join(folders, string(os.PathListSeparator))
}

// find resolves the command as kubectl does, over searchPath.
func (p *loginPlugin) find() (string, error) {
	if filepath.IsAbs(p.Command) {
		return p.Command, nil
	}
	if strings.ContainsAny(p.Command, `/\`) {
		return filepath.Abs(filepath.Join(p.dir, p.Command))
	}
	os.Setenv("PATH", searchPath()) // the program may start others, such as gcloud
	found, err := exec.LookPath(p.Command)
	if err != nil {
		return "", fmt.Errorf("the login program %q is not installed on this computer", p.Command)
	}
	return found, nil
}

// signIn runs the program and puts the credential it prints in c.
func (p *loginPlugin) signIn(ctx context.Context, c *Connection) error {
	path, err := p.find()
	if err != nil {
		return err
	}
	spec := map[string]any{"interactive": false}
	if p.ProvideClusterInfo {
		cluster := map[string]any{"server": c.Server}
		if len(c.CAData) > 0 {
			cluster["certificate-authority-data"] = base64.StdEncoding.EncodeToString(c.CAData)
		}
		if c.TLSServerName != "" {
			cluster["tls-server-name"] = c.TLSServerName
		}
		spec["cluster"] = cluster
	}
	info, err := json.Marshal(map[string]any{"apiVersion": p.APIVersion, "kind": "ExecCredential", "spec": spec})
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, pluginTimeout)
	defer cancel()
	command := exec.CommandContext(ctx, path, p.Args...)
	command.WaitDelay = time.Second // a child it left behind must not keep the helper waiting
	command.Env = os.Environ()
	for _, e := range p.Env {
		command.Env = append(command.Env, e.Name+"="+e.Value)
	}
	command.Env = append(command.Env, "KUBERNETES_EXEC_INFO="+string(info))
	var out, complaint bytes.Buffer
	command.Stdout, command.Stderr = &out, &complaint
	if err := command.Run(); err != nil {
		if ctx.Err() != nil {
			return fmt.Errorf("the login program %q did not finish in time", p.Command)
		}
		said := strings.TrimSpace(complaint.String())
		if len(said) > 400 {
			said = "…" + strings.ToValidUTF8(said[len(said)-400:], "")
		}
		if said == "" {
			said = err.Error()
		}
		return fmt.Errorf("the login program %q failed: %s", p.Command, said)
	}
	var answer struct {
		APIVersion string `json:"apiVersion"`
		Status     struct {
			Token string `json:"token"`
			Cert  string `json:"clientCertificateData"`
			Key   string `json:"clientKeyData"`
		} `json:"status"`
	}
	// What it printed is never repeated in an error: it may hold a credential.
	if json.Unmarshal(out.Bytes(), &answer) != nil || answer.APIVersion != p.APIVersion ||
		(answer.Status.Token == "" && (answer.Status.Cert == "" || answer.Status.Key == "")) {
		return fmt.Errorf("the login program %q gave no usable credential", p.Command)
	}
	c.Token, c.CertData, c.KeyData = answer.Status.Token, []byte(answer.Status.Cert), []byte(answer.Status.Key)
	return nil
}
