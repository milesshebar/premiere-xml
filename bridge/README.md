# premiere-bridge (optional)

Run ExtendScript in Adobe Premiere Pro from the shell, so a script or an agent can import an XML, read the sequence back
and export frames without driving the GUI. It is the "import and read back" half of the premiere-xml verification loop
(`../references/import-verify.md`). It is deliberately small (one Python client, one CEP panel, about 400 lines) and
opens **no network port**.

**Status:** works on macOS with Premiere Pro 2026 (26.x, CEP 12) and 27.0. It is how the import failures in
`../references/import-verify.md` were bisected (duplicate file definitions, audio-less file definitions,
percent-encoded `&` in paths) and how generated XMLs are verified clip by clip (clips, links and levels read back,
frames exported for comparison).
Premiere's dialogs still need a human click, but prrun tells you when one is the likely cause (see Lessons). macOS
only: `prrun` looks for Premiere under
`/Applications`, launches it with `open` and checks it with `pgrep`.

## How it works

- `panel/` is a CEP extension with two entries: a headless one that starts with Premiere (`ApplicationActivate`), and a
  small `Window > Extensions > Premiere Bridge` panel as a fallback. Both run `main.js`. It polls
  `~/.local/state/premiere-bridge/inbox/` every 200 ms for `<id>.jsx`, claims each file with an atomic rename (so it runs
  once even with both entries loaded), evals it with `__adobe_cep__.evalScript`, and writes the result to
  `outbox/<id>.out`. While it runs it touches `alive-<instance>` about once a second, and while a script is inside
  `evalScript` it keeps `busy-<instance>` (the script id and when it started). These liveness files only inform: after
  a timeout `prrun` reads them to say why (the panel isn't loaded, or Premiere took the script and hasn't returned,
  usually a modal dialog), and `prrun doctor` reports the same without sending anything.
- `bin/prrun` is the client. It prepends `jsx/lib.jsx`: `pb.json`, `pb.importXml` (imports one XML into the open
  project with `importFiles` and returns the sequences that actually appeared; it refuses, before calling
  `importFiles`, when no project is open or the path is missing or a folder (symlinked ones included), because a missing path opens a modal that
  blocks the bridge; a name containing `%` is passed through unchecked, since ExtendScript's `File` decodes `%XX`), `pb.seqByName`, `pb.activate`,
  `pb.describe` (every clip's timing, media path, link partners and Volume level) and `pb.frame` (QE `exportFramePNG`,
  which takes a timecode and a path without extension and leaves the playhead alone). `pb.importXml` and `pb.describe`
  run against a fake host in the tests, and unchanged against Premiere 27.0 (2026).

## Trust model

- **No network listener.** Nothing binds a port, there is no HTTP or WebSocket server and no auth token to leak. The
  panel page loads only its local `index.html` and `main.js`.
- **The trust boundary is your user account's filesystem.** Any process running as your user can drop a `.jsx` into
  the inbox and have Premiere run it, and ExtendScript can read and write files and run shell commands
  (`system.callSystem`). That is no more than same-user code execution already allows, but it is real: do not install
  the bridge on an account that runs untrusted code.
- **What the panel checks before running anything:** the state, inbox and outbox directories must be plain directories
  (not symlinks), owned by the current user, with no group or other permission bits (0700); filenames must match
  `^[A-Za-z0-9_.-]+\.jsx$`; a claimed file must be a regular file, not a symlink. Results are written 0600. If a check
  fails, nothing runs and the panel shows why. `prrun` makes the same checks without following symlinks, refuses a
  state directory with macOS ACL entries (`ls -lde` shows them; mode bits don't), and never repairs an existing
  directory that is open to group/other: it stops, because a script planted there would otherwise be trusted. The
  panel also skips any claimed file not owned by you.
- **The folders above it are checked too.** Both `prrun` and the panel refuse unless every folder above the state
  directory (as spelled and as resolved) is owned by root or you and is not writable by group or other without the
  sticky bit; otherwise another user could rename one away and swap in a tree of their own.
- **What the checks can't prove:** the panel itself does not read ACLs (on the state directories or above them), and
  `prrun` reads them only on the three state directories. A same-user process could still race the checks; that is
  inside the boundary above.
- **`PlayerDebugMode` is not specific to this panel.** The panel is unsigned, so it needs `PlayerDebugMode 1` for CEP
  12. The setting is a preference per user (`~/Library/Preferences/com.adobe.CSXS.12.plist`), and for that user it lets
  **every** unsigned CEP extension load in every CEP 12 host app, not just this one. Undo it when you uninstall (below).
- **A timeout is not cancellation.** `prrun` gives up waiting after `--timeout` and removes its script only if the
  panel hasn't claimed it yet. A claimed script has already been handed to Premiere and may still run or finish after
  `prrun` exits 2, so the outcome is unknown: check Premiere's state before retrying, and never blindly retry a
  script that isn't safe to run twice.
- The panel runs with `--enable-nodejs` (it needs `fs` for the inbox). Script contents are never logged. On a timeout
  `prrun` removes its script only if the panel hasn't claimed it yet (see "A timeout is not cancellation").

## Install / undo

```
defaults write com.adobe.CSXS.12 PlayerDebugMode 1    # Premiere 26.x = CEP 12; unsigned panels, all CEP 12 apps, this user
bridge/bin/prrun install                              # copies panel/ to ~/Library/Application Support/Adobe/CEP/extensions/premiere-bridge
ln -s "$PWD/bridge/bin/prrun" ~/.local/bin/prrun      # optional: put prrun on PATH
# undo: rm -r ~/Library/Application\ Support/Adobe/CEP/extensions/premiere-bridge; defaults delete com.adobe.CSXS.12 PlayerDebugMode
```

Re-run `prrun install` after editing `panel/`, then restart Premiere. Older Premiere versions use other CEP numbers
(`com.adobe.CSXS.11` and so on); the manifest asks for Premiere 22.0 or later.

## Use

```
prrun launch                      # background launch (open -g), waits for the bridge
prrun status
prrun eval 'app.project.sequences.numSequences'
prrun run script.jsx              # the body should `return` a value; the result is printed as JSON
prrun doctor                      # sends nothing: panel alive? Premiere stuck on a script (a dialog)?
prrun quit
```

Exit codes: 0 ok, 1 script error (`ERR:` printed), 2 bridge not answering or timed out (outcome unknown, see Trust
model; prrun prints the likely cause), and 1 with a "refusing" message when the state directory fails the checks.
`prrun doctor` exits 0 only when Premiere runs and the panel is alive and idle.

## Lessons

All observed by hand on Premiere 26.x on macOS, 2026, unless marked otherwise; none is covered by the automated tests.

- **Never kill Premiere.** A SIGTERM made AdobeCrashReport relaunch it. Use `prrun quit` (`app.quit()`).
- A modal dialog blocks `evalScript`: the script never returns, so prrun times out (the script is still pending in
  Premiere; see "A timeout is not cancellation"). With the screen locked, the dialog can't be seen. prrun's timeout
  message and `prrun doctor` read the panel's busy marker: "Premiere accepted this script N s ago and has not returned"
  means look for a dialog. A script sent behind it is removed unrun if the panel had not taken it; with both panel
  entries loaded the second one can take it, and then it waits inside Premiere and will probably run once the dialog
  closes: prrun says which, so don't re-send one it says was handed over. Observed on Premiere 27.0 (2026, an
  `alert()`): the panel's heartbeat keeps running behind the dialog, so the message is the "panel is alive" one.
- `app.openFCPXML(xml, proj)` returned false and created an empty folder named after the project. Its second argument is
  a folder prefix, and it imports into the system temp folder. Open or create the project you want
  (`app.newProject(path)` or File > New) and use `pb.importXml`, which calls
  `app.project.importFiles([xml], true, root, false)`.
- `getLinkedItems()` returns `null` for an unlinked clip.
- Premiere's AppleScript dictionary has only `capture` and `editoriginal`, so it can't run scripts.
- **Premiere's dialogs block the bridge, and an agent can't dismiss them.** Premiere exposes no accessibility windows,
  so computer-use tools can neither see nor click inside it. Synthetic clicks (Quartz CGEvent, System Events `click at`)
  are dropped unless the calling process has Accessibility permission (System Events error -25200). With the screen
  unlocked, `screencapture -x -o -l <window id>` does capture a dialog (window ids come from
  `Quartz.CGWindowListCopyWindowInfo`; dialogs are layer 8). So: watch for "File Import Failure" or "Link Media", capture
  it, and ask a human to click.
- **"File Import Failure" lists every file that failed in one import call,** so importing N variants at once bisects
  with a single click.
- **Missing media raises Link Media,** and so does any XML whose media isn't on this machine. Use test XMLs whose media
  is local.
- **Imports into a project that isn't the active one land nowhere.** `app.openFCPXML` opens a temp project, which
  becomes active; close it (`project.closeDocument(0, 0)`) before importing elsewhere.
- **Import one file per call.** A large batch of XMLs in one call crashed Premiere.
- **Read results from what lands, not from the failure dialog.** `importFiles` can return true and import nothing.
- **Volume levels:** `pb.volume` returns Premiere's internal value; dB = 20*log10(value) + 15.
