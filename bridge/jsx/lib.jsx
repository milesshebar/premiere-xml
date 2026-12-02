// premiere-bridge helpers, prepended to every script prrun sends (unless --no-lib). ExtendScript (ES3): no JSON object.
var pb = {};
pb.json = function (v) {
  var t = typeof v;
  if (v === null || v === undefined) return "null";
  if (t === "number") return isFinite(v) ? String(v) : "null";
  if (t === "boolean") return String(v);
  if (t === "string") return '"' + v.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n").replace(/\r/g, "\\r").replace(/\t/g, "\\t") + '"';
  if (v instanceof Array) { var a = []; for (var i = 0; i < v.length; i++) a.push(pb.json(v[i])); return "[" + a.join(",") + "]"; }
  var o = []; for (var k in v) if (v.hasOwnProperty(k) && typeof v[k] !== "function") o.push(pb.json(String(k)) + ":" + pb.json(v[k]));
  return "{" + o.join(",") + "}";
};
pb.TPS = 254016000000;
pb.sec = function (time) { return time ? Number(time.ticks) / pb.TPS : null; };

// Import an FCP7 XML into the OPEN project's root bin with importFiles (the route that works; app.openFCPXML imports into
// a temp project and its second argument is a folder prefix). importFiles can return true and import nothing, so the
// result lists the sequences that actually appeared (waiting up to waitMs, default 10 s); empty means it failed.
// One XML per call (a large batch in one call crashed Premiere). Missing media opens Link Media, which blocks the bridge.
// Refused before importFiles is called: no open project, or a path that is missing or a folder (importFiles on a
// missing path opens a modal that blocks the bridge too).
pb.importXml = function (xmlPath, waitMs) {
  if (!app.project) throw new Error("pb.importXml: no open project; open or create one first");
  // File.length is -1 for a missing path and for a folder, a symlinked one included (Premiere 27.0, 2026: File()
  // returns a Folder only for a folder that is not a symlink, and Folder.exists is true for a plain file too).
  // File() also decodes %XX escapes, so a name with a % in it could be checked as another path: passed through unchecked.
  if (xmlPath.indexOf("%") < 0) {
    var f = new File(xmlPath);
    if (!f.exists || f.length < 0)
      throw new Error("pb.importXml: no such file, or a folder: " + xmlPath + " (nothing imported)");
  }
  var proj = app.project, before = {}, s = proj.sequences, i;
  for (i = 0; i < s.numSequences; i++) before[s[i].sequenceID] = true;
  var ok = proj.importFiles([xmlPath], true, proj.rootItem, false), added = [], waited = 0;
  var limit = (waitMs === undefined) ? 10000 : waitMs;
  while (true) {
    s = app.project.sequences; added = [];
    for (i = 0; i < s.numSequences; i++) if (!before[s[i].sequenceID]) added.push(s[i].name);
    if (added.length || waited >= limit) break;
    $.sleep(250); waited += 250;
  }
  return { returned: ok, sequences: added };
};
pb.seqByName = function (name) {
  var s = app.project.sequences;
  for (var i = 0; i < s.numSequences; i++) if (s[i].name === name) return s[i];
  return null;
};
pb.activate = function (seq) { app.project.openSequence(seq.sequenceID); return app.project.activeSequence && app.project.activeSequence.sequenceID === seq.sequenceID; };

pb.volume = function (clip) {
  try {
    for (var c = 0; c < clip.components.numItems; c++) {
      var comp = clip.components[c];
      if (comp.displayName !== "Volume") continue;
      for (var p = 0; p < comp.properties.numItems; p++) if (comp.properties[p].displayName === "Level") return comp.properties[p].getValue();
    }
  } catch (e) {}
  return null;
};

// Every clip on every track: timing in seconds, media path, link partners (nodeIds), Volume level (audio).
pb.describe = function (seq) {
  var out = { name: seq.name, end: pb.sec(seq.end), video: [], audio: [] };
  var kinds = [["video", seq.videoTracks], ["audio", seq.audioTracks]];
  for (var k = 0; k < kinds.length; k++) {
    var tracks = kinds[k][1];
    for (var t = 0; t < tracks.numTracks; t++) {
      var clips = tracks[t].clips;
      for (var i = 0; i < clips.numItems; i++) {
        var c = clips[i], linked = null, ids = [];
        try { linked = c.getLinkedItems(); } catch (e) { linked = null; }
        if (linked) for (var l = 0; l < linked.numItems; l++) ids.push(String(linked[l].nodeId));
        var media = null; try { media = c.projectItem ? c.projectItem.getMediaPath() : null; } catch (e) {}
        out[kinds[k][0]].push({ track: t + 1, name: c.name, nodeId: String(c.nodeId), start: pb.sec(c.start), end: pb.sec(c.end),
          inPoint: pb.sec(c.inPoint), outPoint: pb.sec(c.outPoint), media: media, linked: ids,
          level: kinds[k][0] === "audio" ? pb.volume(c) : null });
      }
    }
  }
  return out;
};

// Export the active sequence's frame at a timecode string ("HH:MM:SS:FF") to base + ".png" (QE; playhead untouched).
pb.frame = function (timecode, base) {
  app.enableQE();
  var q = qe.project.getActiveSequence();
  if (!q) throw new Error("QE: no active sequence");
  return q.exportFramePNG(timecode, base);
};
