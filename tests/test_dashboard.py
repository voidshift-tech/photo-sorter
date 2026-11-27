"""The dashboard's counts and messages, run with Node on a stand-in page. Skipped without Node."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard"
APP = DASHBOARD / "app.js"
NODE = shutil.which("node")

HARNESS = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r/g, "");
const grab = start => {
  const at = src.indexOf("\n" + start);
  if (at < 0) throw new Error("not found: " + start);
  const line = src.slice(at + 1, src.indexOf("\n", at + 1));
  return line.endsWith(";") || line.endsWith("}") ? line : src.slice(at + 1, src.indexOf("\n}", at) + 2);
};
const parts = ["const fmt ", "const plural ", "const tilde ", "const REASONS", "const plain ", "function confirmMove",
  "function afterMove", "const doneFrom ", "function showDone", "const runById", "function undoResult"].map(grab);
const out = { routed: 0, toasts: [], dialogs: [], lists: [], text: {} };
const node = id => ({ set textContent(v) { out.text[id] = v; }, replaceChildren(...k) { out.text[id] = k.map(String).join(""); } });
const el = (tag, attrs, ...kids) => kids.flat().filter(k => k != null && k !== false).join("");
const stubs = `let S = {}, plan = null, doneInfo = null, mode = "", cats = [];
const stats = { dupes: 0, blurry: 0, aside: 0 };
const document = { body: { classList: { add() {} } } };
const $ = node, icon = () => "", size = () => "", paintIcons = () => {}, setPill = () => {}, setHeader = () => {};
const renderPanel = () => {}, updateStats = () => {}, syncStage = () => {}, confetti = () => {}, countUp = (e, n) => { e.textContent = fmt(n); };
const openSorted = () => {}, newSort = () => {}, confirmUndo = () => {}, startMove = () => {}, openHistory = () => {};
const route = () => { out.routed++; }, toast = t => out.toasts.push(t);
const dialog = (title, body) => out.dialogs.push(body), listDialog = (title, rows, note) => out.lists.push({ title, rows, note });`;
const run = new Function("node", "el", "out", "input", stubs + parts.join("\n") + `
S = input.S; plan = input.plan;
if (input.call === "confirm") confirmMove();
if (input.call === "after") afterMove(input.job);
if (input.call === "done") { doneInfo = doneFrom(S.runs[0]); showDone(false); }
if (input.call === "undo") undoResult(input.result);`);
run(node, el, out, JSON.parse(process.argv[2]));
console.log(JSON.stringify(out));
"""

PLAN = {"run": "r", "library": "C:\\sorted", "items": [{"id": 0}, {"id": 1}]}


@unittest.skipUnless(NODE, "Node is not installed")
class DashboardTest(unittest.TestCase):
    def page(self, call, **given):
        given = {"call": call, "S": {"runs": []}, "plan": PLAN, **given}
        done = subprocess.run([NODE, "-e", HARNESS, str(APP), json.dumps(given)], capture_output=True,
                              encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def run_of(self, moved, items, state="moved", pending=()):
        return {"run": "r", "moved": moved, "items": items, "state": state, "stayed": [], "pending": list(pending)}

    def test_confirm_and_done_count_items(self):
        self.assertIn("2 items will be moved", self.page("confirm")["dialogs"][0])
        S = {"runs": [self.run_of(5, 2)], "report": {"kind": "move", "run": "r", "moved": 5, "stayed": [],
                                                     "paths": {"0": "a", "1": "b"}}}
        out = self.page("after", S=S, job={"error": None})
        self.assertEqual((out["text"]["bigN"], out["text"]["bigWord"]), ("2", "items moved"))

    def test_no_report_after_a_restart_reads_the_journal(self):
        S = {"runs": [self.run_of(5, 2)], "report": {"kind": "recover", "reports": []}}
        out = self.page("after", S=S, job={"error": None})
        self.assertEqual(out["routed"], 1)
        self.assertNotIn("bigN", out["text"])

    def test_an_interrupted_sort_does_not_claim_none_moved(self):
        S = {"runs": [self.run_of(0, 0, "interrupted", [{"path": "a", "now": "b", "reason": "c"}])]}
        out = self.page("done", S=S)
        self.assertEqual(out["text"]["bigWord"], "items confirmed moved")
        self.assertIn("unclear", out["text"]["chips"])

    def test_a_file_that_is_back_is_not_listed_as_waiting(self):
        result = {"restored": 1, "gone": [], "pending": [{"path": "C:\\a\\1", "now": "C:\\s\\1", "reason": "x"}],
                  "split": [{"path": "C:\\a\\2", "now": "C:\\a\\2", "reason": "y"}]}
        listed = self.page("undo", result=result)["lists"][0]
        self.assertIn("1 waiting", listed["title"])
        self.assertEqual([row[1] for row in listed["rows"]], ["still at C:\\s\\1: x", "now at C:\\a\\2: y"])


class PageTest(unittest.TestCase):
    """The page and its script agree; a missing element stops the whole page before anything shows."""

    def test_every_element_the_script_names_is_on_the_page(self):
        page = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        ids = set(re.findall(r'(?<![\w-])id="([^"]+)"', page))
        named = set(re.findall(r'\$\("([^"]+)"\)', APP.read_text(encoding="utf-8")))
        self.assertTrue(named)
        self.assertEqual(named - ids, set())

    def test_one_dark_theme_and_no_emoji_folder_icons(self):
        script = APP.read_text(encoding="utf-8")
        page = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        styles = "".join((DASHBOARD / name).read_text(encoding="utf-8") for name in ("tokens.css", "components.css", "app.css"))
        for text in (script, page, styles):
            self.assertNotIn("data-theme", text)
            self.assertNotIn("localStorage", text)
        for mark in ("📁", "🗂", "🌫", "🎬", "▶"):
            self.assertNotIn(mark, script)
        for colour in ("#06070b", "#0e121e", "#f3eee7", "#a29d97", "#a8937a", "#c9b8a1", "#10131c", "Sitka Display"):
            self.assertIn(colour, styles)

    def test_the_3d_view_is_optional(self):
        script = APP.read_text(encoding="utf-8")
        self.assertIn('import("./stage3d.js")', script)
        self.assertIn(".catch(e => flat(", script)
        self.assertIn('onLost: () => flat("context lost")', script)
