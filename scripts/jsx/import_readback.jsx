// Import one xmeml into the OPEN Premiere project, read it back, and export check frames: the final check before
// delivering an XML (references/import-verify.md, "The verification recipe").
// Run with prrun (this repo's bridge/bin/prrun), prefixed by a header, e.g.
//   var XML = "/abs/path/My Sequence.xml";        // required; one XML per call (large batches crashed Premiere)
//   var SEQNAME = "My Sequence";                  // required; the imported sequence's name starts with this
//   var FRAMES = [["00:00:18:15", "/abs/dir/f_0018.50"], ...];  // optional: pb.frame writes <base>.png
//   var TONEMAP = true;                           // optional (default true): Auto Tone Map Media, needed for HLG/PQ
//   var DROP_REPORT = true;                       // optional (default true): delete the "FCP Translation Results" item
// then: { cat header.jsx; cat import_readback.jsx; } > /tmp/ir.jsx && prrun run /tmp/ir.jsx
// Returns pb.describe(seq) (per clip: track, start, end, source in, media path, links, level) plus the frame results,
// to compare against the XML clip by clip. importFiles can return true and import nothing, so a missing sequence is an
// error, not a pass. Media must be local (otherwise Link Media opens a dialog that blocks prrun).
if (typeof XML === "undefined" || typeof SEQNAME === "undefined") return {error: "define XML and SEQNAME in a header first"};
if (!app.project) return {error: "no open project; open or create one first"};
// importFiles on a missing path opens a modal that blocks prrun: refuse first. File.length is -1 for a missing path
// and for any folder; File() decodes %XX, so a name with a % in it is passed through unchecked.
if (XML.indexOf("%") < 0 && (!new File(XML).exists || new File(XML).length < 0))
  return {error: "not an existing XML file, nothing imported: " + XML};
var proj = app.project, root = proj.rootItem;
var ok = proj.importFiles([XML], true, root, false); $.sleep(8000);
var s = null; for (var i = 0; i < proj.sequences.numSequences; i++) if (proj.sequences[i].name.indexOf(SEQNAME) === 0) s = proj.sequences[i];
if (!s) return {error: "sequence not found after import", importFiles: ok};
if (typeof TONEMAP === "undefined" || TONEMAP) { var st = s.getSettings(); st.autoToneMapEnabled = true; s.setSettings(st); }
if (typeof DROP_REPORT === "undefined" || DROP_REPORT) {
  // Premiere adds its "FCP Translation Results" report to the project; its "+6db clamp" text is wrong (the cap is +15 dB).
  var junk = root.createBin("_delete"); for (var i = root.children.numItems - 1; i >= 0; i--) if (root.children[i].name.indexOf("FCP Translation Results") === 0) root.children[i].moveBin(junk); junk.deleteBin();
}
pb.activate(s); $.sleep(1500);
var d = pb.describe(s); d.importFiles = ok; d.toneMap = s.getSettings().autoToneMapEnabled; d.frames = [];
if (typeof FRAMES !== "undefined") for (var i = 0; i < FRAMES.length; i++) d.frames.push(String(pb.frame(FRAMES[i][0], FRAMES[i][1])));
return d;
