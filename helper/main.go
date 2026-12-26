// resilience-v2-helper runs on the user's computer, started by the extension page through Docker
// Desktop's SDK. It is the only part of v2 that can read the user's kubeconfig.
//
//	resilience-v2-helper list               the kubeconfig's contexts, and whether each can be used and answers
//	resilience-v2-helper connect <context>  create the backend's full-access account there; print its kubeconfig
//	resilience-v2-helper connect <context> <plugin id>  the same, signing in with the login program the user approved
//
// Every answer is one JSON object on stdout with "ok". Errors are answers too (exit code 0), because the
// SDK hides the output of a command that fails.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"sync"
	"time"
)

type contextInfo struct {
	Name      string      `json:"name"`
	Server    string      `json:"server"`
	Auth      string      `json:"auth"`
	Current   bool        `json:"current"`
	Usable    bool        `json:"usable"`
	Reason    string      `json:"reason,omitempty"`
	Reachable *bool       `json:"reachable"`        // null when it was not tried
	Plugin    *pluginInfo `json:"plugin,omitempty"` // the login program that connecting would run
}

func list(ctx context.Context) map[string]any {
	k, err := loadKubeconfig(kubeconfigPaths())
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	infos := make([]contextInfo, len(k.Contexts))
	var wait sync.WaitGroup
	for i, c := range k.Contexts {
		info := contextInfo{Name: c.Name, Current: c.Name == k.CurrentContext}
		cluster, user, _, _, err := k.lookup(c.Name)
		if err != nil {
			info.Reason = err.Error()
			infos[i] = info
			continue
		}
		info.Server, info.Auth = text(cluster, "server"), authKind(user)
		info.Reason = refusal(cluster, user)
		connection, err := k.connection(c.Name)
		if info.Reason == "" && err != nil {
			info.Reason = err.Error()
		}
		info.Usable = info.Reason == ""
		if info.Usable && connection.Plugin != nil {
			info.Plugin = connection.Plugin.info()
		}
		infos[i] = info
		if info.Usable {
			wait.Add(1)
			go func(i int) {
				defer wait.Done()
				ok := reachable(ctx, connection)
				infos[i].Reachable = &ok
			}(i)
		}
	}
	wait.Wait()
	return map[string]any{"ok": true, "contexts": infos}
}

// connect runs a login program only when approved is the ID that list gave for it.
func connect(ctx context.Context, name, approved string) map[string]any {
	k, err := loadKubeconfig(kubeconfigPaths())
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	connection, err := k.connection(name)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	if p := connection.Plugin; p != nil {
		if p.info().ID != approved {
			return map[string]any{"ok": false, "error": "it signs in with a login program that you have not approved. Choose it on the Connect page"}
		}
		if err := p.signIn(ctx, connection); err != nil {
			return map[string]any{"ok": false, "error": err.Error()}
		}
	}
	client, err := newAPIClient(connection, requestTimeout)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	token, expires, err := grantAccess(ctx, client)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	kubeconfig, err := backendKubeconfig(name, connection, token)
	if err != nil {
		return map[string]any{"ok": false, "error": "the backend kubeconfig could not be written"}
	}
	return map[string]any{"ok": true, "context": name, "account": namespace + "/" + accountName,
		"expiresAt": expires.UTC().Format(time.RFC3339), "kubeconfig": kubeconfig}
}

func main() {
	limit := 60 * time.Second
	if len(os.Args) == 4 {
		limit += pluginTimeout
	}
	ctx, cancel := context.WithTimeout(context.Background(), limit)
	defer cancel()
	var answer map[string]any
	switch {
	case len(os.Args) == 2 && os.Args[1] == "list":
		answer = list(ctx)
	case len(os.Args) == 3 && os.Args[1] == "connect":
		answer = connect(ctx, os.Args[2], "")
	case len(os.Args) == 4 && os.Args[1] == "connect":
		answer = connect(ctx, os.Args[2], os.Args[3])
	default:
		fmt.Fprintln(os.Stderr, "usage: resilience-v2-helper list | connect <context> [<plugin id>]")
		os.Exit(2)
	}
	_ = json.NewEncoder(os.Stdout).Encode(answer)
}
