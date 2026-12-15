import json
from pathlib import Path
import shutil
import tempfile
import unittest
from tools.build_pages import ROOT, ALIASES, OLD_LINKS, build, exports, verify


class Site(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.output=self.root/"output"
        for channel in ALIASES:
            shutil.copyfile(ROOT/(channel+".json"),self.root/(channel+".json"))
        shutil.copytree(ROOT/"releases",self.root/"releases")
        shutil.copyfile(ROOT/"CHANGELOG.md", self.root/"CHANGELOG.md")

    def test_links_and_allowlist(self):
        (self.root/"secret.txt").write_text("private")
        build(self.root,self.output)
        self.assertFalse((self.output/"secret.txt").exists())
        for channel,names in ALIASES.items():
            obj=json.loads((self.output/(channel+".json")).read_bytes())
            for name in names:
                verify(self.output/name,obj)
            if channel=="stable":
                self.assertEqual((self.output/"index.html").read_text().strip(),obj["version"])
        for tag,name in OLD_LINKS.items():
            self.assertEqual((self.output/name).read_bytes(),(self.root/"releases"/tag/name).read_bytes())
        with self.assertRaises(ValueError):
            build(self.root,self.output)

    def test_published_history_matches_all_summaries_and_preserves_legacy_links(self):
        (self.root/"release-notes").mkdir()
        (self.root/"release-notes"/"internal.md").write_text("private")
        build(self.root,self.output)
        self.assertFalse((self.output/"release-notes").exists())
        history=(self.output/"CHANGELOG.md").read_text()
        self.assertEqual(history, (self.root/"CHANGELOG.md").read_text())
        self.assertLess(history.index("[v3.18]"),history.index("[v3.17]"))
        self.assertLess(history.index("[v3.16]"),history.index("[v3.16-beta.1]"))
        for index in (self.output/"releases").glob("*/manifest.json"):
            meta=json.loads(index.read_bytes())
            text=index.with_name("release.md")
            self.assertEqual(text.read_bytes(),(meta["summary"]+"\n").encode())
            self.assertEqual(history.count(f"[{meta['tag']}]({text.relative_to(self.output)})"),1)
            self.assertIn(meta["summary"],history)

    def test_reject_missing_or_modified_archive_text_and_symlinks(self):
        for file in (self.root/"releases/v3.18/release.md", self.root/"CHANGELOG.md"):
            original=file.read_bytes()
            for data in (b"",original+b"unapproved"):
                file.write_bytes(data)
                with self.assertRaises(ValueError):
                    exports(self.root)
            file.unlink()
            with self.assertRaises(ValueError):
                exports(self.root)
            target=self.root/"link-target"
            target.write_bytes(original)
            file.symlink_to(target)
            with self.assertRaises(ValueError):
                exports(self.root)
            file.unlink()
            file.write_bytes(original)

    def test_reject_missing_player_text(self):
        for path in [self.root/"stable.json", self.root/"releases/v3.18/manifest.json"]:
            original=path.read_bytes()
            obj=json.loads(original)
            for summary in ["", "  \n "]:
                path.write_text(json.dumps(dict(obj,summary=summary)))
                with self.assertRaisesRegex(ValueError,"Invalid summary"):
                    exports(self.root)
            path.write_bytes(original)

    def test_reject_stale_index_and_modified_apk(self):
        index=self.root/"stable.json"
        current=index.read_bytes()
        index.write_bytes((self.root/"releases/v3.16/manifest.json").read_bytes())
        with self.assertRaisesRegex(ValueError,"Stale"):
            exports(self.root)
        index.write_bytes(current)
        (self.root/"releases/v3.18/Digoria-3.18.apk").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            exports(self.root)

    def test_reject_wrong_host_and_extra_files(self):
        path=self.root/"releases/v3.18"
        extra=path/"notes.txt"
        extra.touch()
        with self.assertRaisesRegex(ValueError,"Unexpected files"):
            exports(self.root)
        extra.unlink()
        manifest=path/"manifest.json"
        obj=json.loads(manifest.read_text())
        obj["apkUrl"]="https://example.org/Digoria-3.18.apk"
        manifest.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError,"apkUrl"):
            exports(self.root)
