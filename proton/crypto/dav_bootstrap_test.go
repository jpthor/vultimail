//go:build vmfixture

package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Every file, identity and IPC endpoint belongs to this temporary fixture.
// This harness can launch only the owner linked against the offline transport.
type davSetup struct {
	t                                      *testing.T
	ctx                                    context.Context
	owner, state, id, address, socket, bin string
}

func (s davSetup) write(path string, data record) {
	s.t.Helper()
	if err := os.WriteFile(path, driveJSON(data), 0600); err != nil {
		s.t.Fatal(err)
	}
}
func (s davSetup) command(args ...string) *exec.Cmd {
	cmd := exec.CommandContext(s.ctx, s.bin, args...)
	cmd.Env = []string{"VULTIMAIL_AUTH_DIR=" + s.owner, "VULTIMAIL_MOCK_DIR=" + s.owner}
	return cmd
}
func (s davSetup) run(ok bool, args ...string) {
	s.t.Helper()
	out, err := s.command(args...).CombinedOutput()
	if len(out) != 0 || (err == nil) != ok || s.ctx.Err() != nil {
		s.t.Fatalf("unexpected result for %s, err=%v and output length %d", args[0], err, len(out))
	}
}
func (s davSetup) start(args ...string) *exec.Cmd {
	s.t.Helper()
	cmd := s.command(args...)
	if err := cmd.Start(); err != nil {
		s.t.Fatal(err)
	}
	s.t.Cleanup(func() {
		if cmd.ProcessState == nil {
			cmd.Process.Kill()
			cmd.Wait()
		}
	})
	for i := 0; i < 400; i++ {
		if _, err := os.Stat(s.owner + "/adapter.identity"); err == nil {
			if conn, e := net.DialTimeout("unix", s.socket, time.Second); e == nil {
				conn.Close()
				return cmd
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	s.t.Fatal("synthetic owner did not listen")
	return nil
}

func newDAVSetup(t *testing.T, base, name string, shared, cal bool) davSetup {
	t.Helper()
	bin := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN")
	if bin == "" {
		t.Skip("mock owner required")
	}
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-auth-mock" || os.Geteuid() == 0 {
		t.Fatal("unprivileged mock required")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	t.Cleanup(cancel)
	home := base + "/owner-" + name
	s := davSetup{t, ctx, home, base + "/" + name, name + "-account", name + "@example.invalid", home + "/socket", bin}
	for _, dir := range []string{home, s.state} {
		if err := os.Mkdir(dir, 0700); err != nil {
			t.Fatal(err)
		}
	}
	fp := strings.Repeat("F", 40)
	profile := record{"fingerprint": fp, "address": s.address, "user_id": s.id, "contacts": true, "blocked_senders": []string{}}
	if cal {
		profile["calendar_id"] = "work"
	}
	file := base + "/profile-" + name
	sharedProfile := record{"fingerprint": fp, "address": s.address, "user_id": s.id, "contacts": true, "mail": true, "worker_uid": os.Geteuid() + 1, "blocked_senders": []string{}}
	s.write(file, sharedProfile)
	s.run(false, "--init-dav", file)
	if shared {
		s.run(true, "--init", file)
		s.run(false, "--serve-dav")
		if err := os.Mkdir(home+"/mock-adapter", 0711); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(home+"/mock-adapter", 0711); err != nil {
			t.Fatal(err)
		}
		s.socket = home + "/mock-adapter/adapter.sock"
	} else {
		s.write(file, profile)
		s.run(true, "--init-dav", file)
		s.run(false, "--init-dav", file)
		if _, err := os.Lstat(home + "/worker.json"); !os.IsNotExist(err) {
			t.Fatal("DAV-only worker handoff")
		}
	}
	s.write(home+"/users.json", record{"Code": 1000, "User": record{"ID": s.id}})
	s.write(home+"/addresses.json", record{"Code": 1000, "Addresses": []record{{"ID": "fixture-address", "Email": s.address, "Status": 1}}})
	s.write(home+"/calendars.json", record{"Code": 1000, "Calendars": []record{{"ID": "work", "Name": "Work"}}})
	s.write(home+"/protonlite-session."+fp+".gpg", record{"version": 1, "uid": "fixture-uid", "username": s.address, "access_token": "fixture-access", "refresh_token": "fixture-refresh", "salted_key_pass": ""})
	mounts := []record{}
	if cal {
		mounts = append(mounts, record{"id": "work", "title": name + " calendar", "alias": "default", "color": "abcdef"})
	}
	s.write(home+"/contacts.json", record{"Code": 1000, "Total": 1, "Contacts": []record{{"ID": "contact-1"}}})
	card := "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:shared-id\r\nFN:" + name + "\r\nEND:VCARD\r\n"
	s.write(home+"/contact.json", record{"Code": 1000, "Contact": record{"ID": "contact-1", "Cards": []record{{"Type": 0, "Data": card}}}})
	plan := record{"user_id": "wrong-account", "address": s.address, "start": "20261220T000000Z", "end": "20261225T000000Z", "calendars": mounts}
	s.write(file, plan)
	s.run(false, "--dav-candidate", s.state, file)
	plan["user_id"] = s.id
	if cal {
		mounts[0]["id"] = "stale"
		s.write(file, plan)
		s.run(false, "--dav-candidate", s.state, file)
		mounts[0]["id"] = "work"
	}
	s.write(file, plan)
	s.run(true, "--dav-candidate", s.state, file)
	s.run(false, "--dav-candidate", s.state, file)
	info := fixture[os.FileInfo](t)(os.Lstat(s.state + "/candidate.json"))
	if info.Mode() != 0600 {
		t.Fatal("candidate permissions")
	}
	return s
}

func TestOwnerSharedRestart(t *testing.T) {
	dir := fixture[string](t)(os.MkdirTemp("/tmp", "vm-restart-"))
	t.Cleanup(func() { os.RemoveAll(dir) })
	s := newDAVSetup(t, dir, "first", true, false)
	owner := s.start()
	s.run(false, "--identity")
	owner.Process.Kill()
	owner.Wait()
	again := s.start()
	again.Process.Kill()
	again.Wait()
	// A different listener must survive startup even in a writable fixture.
	if err := os.Remove(s.socket); err != nil {
		t.Fatal(err)
	}
	peer := fixture[net.Listener](t)(net.Listen("unix", s.socket))
	defer peer.Close()
	output, err := s.command().CombinedOutput()
	if err == nil || len(output) != 0 || s.ctx.Err() != nil {
		t.Fatal("unexpected takeover")
	}
	fixture[net.Conn](t)(net.DialTimeout("unix", s.socket, time.Second)).Close()
}

func TestDAVBootstrap(t *testing.T) {
	t.Run("dedicated", func(t *testing.T) { testFamilyOwners(t, false) })
	t.Run("reuseMCP", func(t *testing.T) { testFamilyOwners(t, true) })
}

func testFamilyOwners(t *testing.T, shared bool) {
	gateway := os.Getenv("VULTIDAV_BLOOD_BIN")
	if gateway == "" {
		t.Skip("gateway required")
	}
	if !filepath.IsAbs(gateway) || filepath.Base(gateway) != "davpilot" {
		t.Fatal("test gateway required")
	}
	dir := fixture[string](t)(os.MkdirTemp("/tmp", "vm-family-"))
	t.Cleanup(func() { os.RemoveAll(dir) })
	first := newDAVSetup(t, dir, "first", false, true)
	second := newDAVSetup(t, dir, "second", shared, false)
	owner := first.start("--serve-dav")
	if shared {
		second.start()
	} else {
		second.start("--serve-dav")
	}
	reserved := fixture[net.Listener](t)(net.Listen("tcp4", "127.0.0.1:0"))
	defer reserved.Close()
	port := reserved.Addr().(*net.TCPAddr).Port
	site := dir + "/family.toml"
	raw := fmt.Sprintf("origin='https://dav.example.invalid'\nport=%d\nmax_parallel=1\n[users.first]\naddress='first@example.invalid'\ncalendars=[{name='first calendar',color='abcdef'}]\n[users.second]\naddress='second@example.invalid'\ncalendars=[]\n", port)
	if err := os.WriteFile(site, []byte(raw), 0600); err != nil {
		t.Fatal(err)
	}
	command := func(args ...string) *exec.Cmd {
		cmd := exec.CommandContext(first.ctx, gateway, append([]string{"--config", site, "--state", dir}, args...)...)
		cmd.Env = []string{}
		return cmd
	}
	if err := command("check").Run(); err != nil {
		t.Fatal("family check", err)
	}
	headers := map[string]string{}
	for _, s := range []davSetup{first, second} {
		name := filepath.Base(s.state)
		if err := command("enroll", name).Run(); err != nil {
			t.Fatalf("enroll %s: %v", name, err)
		}
		if command("enroll", name).Run() == nil {
			t.Fatal("replaced existing device policy")
		}
		check := exec.CommandContext(s.ctx, gateway, "check")
		check.Env = []string{"VULTIDAV_CONFIG_DIR=" + s.state}
		if err := check.Run(); err != nil {
			t.Fatal("check after enrollment", err)
		}
		cfg := record{}
		path := s.state + "/config.json"
		data := fixture[[]byte](t)(os.ReadFile(path))
		if json.Unmarshal(data, &cfg) != nil || cfg["socket"] != s.socket || !bytes.Contains(data, []byte("\"devices\":[]")) {
			t.Fatal("incorrect candidate")
		}
		// No terminal in CI. Supply a generated synthetic device hash instead
		// of weakening pair's controlling-terminal requirement.
		headers[name] = "Basic " + base64.StdEncoding.EncodeToString([]byte("vulti:"+rand.Text()+rand.Text()))
		scope := "contacts"
		if name == "first" {
			scope = "all"
		}
		cfg["devices"] = []record{{"scope": scope, "label": "phone", "authorization_sha256": fmt.Sprintf("%x", sha256.Sum256([]byte(headers[name])))}}
		s.write(path, cfg)
	}
	reserved.Close()
	cmd := command("serve")
	out := fixture[io.ReadCloser](t)(cmd.StdoutPipe())
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	line := fixture[string](t)(bufio.NewReader(out).ReadString('\n'))
	if strings.TrimSpace(line) != fmt.Sprint(port) {
		t.Fatal("wrong gateway port")
	}
	client := http.Client{Timeout: 4 * time.Second, Transport: &http.Transport{Proxy: nil}}
	probe := func(name string) {
		req := fixture[*http.Request](t)(http.NewRequest("PROPFIND", fmt.Sprintf("http://127.0.0.1:%d/vulti/", port), nil))
		req.Host = "dav.example.invalid"
		req.Header.Set("Depth", "1")
		req.Header.Set("Authorization", headers[name])
		res := fixture[*http.Response](t)(client.Do(req))
		defer res.Body.Close()
		xml := string(fixture[[]byte](t)(io.ReadAll(res.Body)))
		if res.StatusCode != 207 || !strings.Contains(xml, "/vulti/contacts/") || strings.Contains(xml, "first calendar") != (name == "first") || strings.Contains(xml, "/vulti/default/") != (name == "first") {
			t.Fatalf("family discovery %s returned %d", name, res.StatusCode)
		}
		// Same UID in both tenants. A fresh GET must reach the correct owner
		// even after its listener was killed and reclaimed.
		url := fmt.Sprintf("http://127.0.0.1:%d/vulti/contacts/%x.vcf", port, sha256.Sum256([]byte("shared-id")))
		get := fixture[*http.Request](t)(http.NewRequest("GET", url, nil))
		get.Host = req.Host
		get.Header.Set("Authorization", headers[name])
		read := fixture[*http.Response](t)(client.Do(get))
		defer read.Body.Close()
		body := fixture[[]byte](t)(io.ReadAll(read.Body))
		if read.StatusCode != 200 || !bytes.Contains(body, []byte("FN:"+name+"\r\n")) {
			t.Fatalf("wrong tenant card %s (%d)", name, read.StatusCode)
		}
	}
	probe("first")
	probe("second")
	owner.Process.Kill()
	owner.Wait()
	first.start("--serve-dav")
	probe("first")
	probe("second")
}
