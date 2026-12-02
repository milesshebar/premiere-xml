// premiere-bridge panel: run ExtendScript files dropped into a private inbox, write each result to the outbox.
//
// Protocol (bin/prrun is the client):
//   ~/.local/state/premiere-bridge/inbox/<id>.jsx    script (written as .part, then renamed)
//   ~/.local/state/premiere-bridge/outbox/<id>.out   whatever the script's last expression returned, as a string
// Both the headless and the visible extension load this file; a script is claimed by an atomic rename, so it runs once.
// Safety: the state directory must be a real directory owned by this user with no group/other access, and no folder
// above it may be replaceable by another user, or nothing runs.
// Liveness (read by `prrun doctor` and by prrun after a timeout; it never decides anything):
//   alive-<instance>   touched about once a second while this panel's JavaScript runs
//   busy-<instance>    {"id", "since"} while a script it claimed is inside evalScript; removed when the result arrives
// A busy marker that keeps aging means Premiere has not returned: usually a modal dialog, or a long export.
(function () {
  var req = (typeof require !== "undefined") ? require : (window.cep_node && window.cep_node.require);
  var statusEl = document.getElementById("s");
  function status(t) { if (statusEl) statusEl.textContent = t; }
  if (!req) { status("Node.js is not enabled for this panel (--enable-nodejs)."); return; }
  var fs = req("fs"), path = req("path"), os = req("os");
  var ROOT = path.join(os.homedir(), ".local", "state", "premiere-bridge");
  var INBOX = path.join(ROOT, "inbox"), OUTBOX = path.join(ROOT, "outbox");
  var ME = Math.random().toString(36).slice(2, 8);
  var busy = false, ran = 0;

  var UID = (typeof process !== "undefined" && process.getuid) ? process.getuid() : null;
  function privateDir(p) {
    try { fs.mkdirSync(p, { recursive: true, mode: 448 }); } catch (e) {}
    var st = fs.lstatSync(p);
    if (!st.isDirectory() || st.isSymbolicLink()) throw new Error(p + " is not a plain directory");
    if (UID !== null && st.uid !== UID) throw new Error(p + " is not owned by this user");
    if ((st.mode & 63) !== 0) throw new Error(p + " is readable by others (chmod 700 it)");
  }
  // Every folder above ROOT (as spelled and as resolved) must be owned by root or this user, and not writable by group
  // or other unless sticky: otherwise another user could rename it away and swap in a tree of their own.
  function safeAncestors(p) {
    var seen = {}, starts = [p], q = p;
    while (true) {   // resolve the nearest folder that exists, so a symlink above a not-yet-created ROOT is still seen
      try { var real = fs.realpathSync(q); if (real !== q) starts.push(path.join(real, path.relative(q, p))); break; }
      catch (e) { var up0 = path.dirname(q); if (up0 === q) break; q = up0; }
    }
    starts.forEach(function (start) {
      var a = path.dirname(start);
      while (!seen[a]) {
        seen[a] = true;
        var st = fs.lstatSync(a);
        if (UID !== null && st.uid !== 0 && st.uid !== UID) throw new Error(a + " is owned by another user");
        if (!st.isSymbolicLink() && (st.mode & 18) !== 0 && (st.mode & 512) === 0) throw new Error(a + " is writable by others");
        var up = path.dirname(a); if (up === a) break; a = up;
      }
    });
  }
  function mark(name, text) {   // liveness files: private, best effort; "wx" never writes through a planted symlink
    var f = path.join(ROOT, name);
    try { fs.unlinkSync(f + ".part"); } catch (e) {}
    try { fs.writeFileSync(f + ".part", text, { mode: 384, flag: "wx" }); fs.renameSync(f + ".part", f); } catch (e) {}
  }
  function unmark(name) { try { fs.unlinkSync(path.join(ROOT, name)); } catch (e) {} }
  var lastAlive = 0, swept = false;
  // A new instance means Premiere or the panel (re)started: liveness files no live instance has refreshed in 30 s are
  // left over from an instance that is gone.
  function sweepLeftovers() {
    try {
      fs.readdirSync(ROOT).forEach(function (n) {
        var m = /^alive-([a-z0-9]+)$/.exec(n);
        if (!m) return;
        var st = fs.lstatSync(path.join(ROOT, n));
        if (st.isFile() && Date.now() - st.mtimeMs > 30000) { unmark(n); unmark("busy-" + m[1]); }
      });
    } catch (e) {}
  }

  function tick() {
    var names;
    try { safeAncestors(ROOT); privateDir(ROOT); privateDir(INBOX); privateDir(OUTBOX); }
    catch (e) { status("refusing to run: " + e.message); return; }
    if (!swept) { sweepLeftovers(); swept = true; }
    var now = Date.now();
    if (now - lastAlive >= 1000) { mark("alive-" + ME, String(now)); lastAlive = now; }
    if (busy) return;
    try { names = fs.readdirSync(INBOX); } catch (e) { status("refusing to run: " + e.message); return; }
    var next = names.filter(function (n) { return /^[A-Za-z0-9_.-]+\.jsx$/.test(n); }).sort()[0];
    if (!next) return;
    var id = next.slice(0, -4), src = path.join(INBOX, next), claimed = src + "." + ME + ".running";
    try { fs.renameSync(src, claimed); } catch (e) { return; }             // the other instance took it
    var st = fs.lstatSync(claimed);
    var mine = !(typeof process !== "undefined" && process.getuid) || st.uid === process.getuid();
    if (!st.isFile() || st.isSymbolicLink() || !mine) { try { fs.unlinkSync(claimed); } catch (e) {} return; }
    var code = fs.readFileSync(claimed, "utf8");
    busy = true; status("running " + id);
    mark("busy-" + ME, JSON.stringify({ id: id, since: Date.now() }));
    window.__adobe_cep__.evalScript(code, function (result) {
      unmark("busy-" + ME);
      var out = path.join(OUTBOX, id + ".out");
      try { fs.writeFileSync(out + ".part", String(result), { mode: 384 }); fs.renameSync(out + ".part", out); } catch (e) {}
      try { fs.unlinkSync(claimed); } catch (e) {}
      busy = false; ran += 1; status("ready (" + ran + " run)");
    });
  }
  status("ready");
  setInterval(tick, 200);
})();
