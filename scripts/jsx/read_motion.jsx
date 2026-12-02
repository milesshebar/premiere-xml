// Dump every video clip's Motion values in a Premiere sequence, for checking Basic Motion written in an xmeml.
// Run with prrun (this repo's bridge/bin/prrun), prefixed by a header that names the sequence:
//   { echo 'var SEQNAME = "My Sequence";'; cat read_motion.jsx; } > /tmp/rm.jsx && prrun run /tmp/rm.jsx
// Per clip: track, start (s), name, every Motion property (Position comes back as a 0-1 fraction of the sequence
// frame; Scale, Rotation, Anchor Point, ...) and the source frame size Premiere reports (Column.Intrinsic.VideoInfo).
// Compare against the XML with the source-normalized center rule in references/motion-speed.md.
if (typeof SEQNAME === "undefined") return {error: "define SEQNAME in a header first"};
var s = pb.seqByName(SEQNAME); if (!s) return {error: "no sequence named " + SEQNAME};
var out = [];
function motion(c) {
  var r = {};
  for (var k = 0; k < c.components.numItems; k++) {
    var comp = c.components[k];
    if (comp.displayName !== "Motion") continue;
    for (var p = 0; p < comp.properties.numItems; p++) { var pr = comp.properties[p]; try { var v = pr.getValue(); r[pr.displayName] = (v instanceof Array) ? v.join(",") : String(v); } catch (e) {} }
  }
  return r;
}
function dims(pi) {
  try { var m = pi.getProjectMetadata(); var v = /<premierePrivateProjectMetaData:Column\.Intrinsic\.VideoInfo>([^<]*)</.exec(m); return v ? v[1] : null; } catch (e) { return null; }
}
for (var t = 0; t < s.videoTracks.numTracks; t++) {
  var cl = s.videoTracks[t].clips;
  for (var i = 0; i < cl.numItems; i++) {
    var c = cl[i];
    out.push({ track: t + 1, start: pb.sec(c.start), name: c.name, motion: motion(c), info: c.projectItem ? dims(c.projectItem) : null });
  }
}
return out;
