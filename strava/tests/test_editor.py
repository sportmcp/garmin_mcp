import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import strava_mcp as app


class Editor(unittest.IsolatedAsyncioTestCase):
    async def test_editor(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            app, "profile", return_value=Path(tmp)
        ), patch.object(app, "session", app.Session(idle=0.25)):
            self.addAsyncCleanup(app.session.close)
            state = dict(title="Old", notes="Secret", description="Public", visibility="everyone")
            writes = []

            async def route(r):
                if r.request.method == "POST":
                    writes.append(r.request.url)
                    state.update({k: v[0] for k, v in parse_qs(
                        r.request.post_data, keep_blank_values=True).items()})
                options = "".join(
                    f'<option value="{v}" {"selected" if state["visibility"] == v else ""}>{label}</option>'
                    for v, label in zip(app.LABELS, ["Everyone", "Followers", "Only You"]))
                await r.fulfill(content_type="text/html", body=f"""
                    <form method="post">
                    <input id="activity_name" name="title" value="{state['title']}">
                    <textarea id="activity_private_note" name="notes">{state['notes']}</textarea>
                    <textarea id="activity_description" name="description">{state['description']}</textarea>
                    <select id="activity_visibility" name="visibility">{options}</select>
                    <button class="btn btn-primary save btn-save-activity">Save</button></form>
                    <button type="button">Save</button>""")

            async with app.session.page() as p:
                await p.context.route("**/*", route)
                await p.context.add_cookies([dict(name="test", value="ok", url=app.BASE, expires=2000000000)])
            self.assertEqual(await app.get_strava_activity("123"), state)
            await app.update_strava_activity("123", title="New", notes="", visibility="only_me")
            self.assertEqual(state, dict(title="New", notes="", description="Public", visibility="only_me"))
            await app.update_strava_activity("123", title="New")
            self.assertEqual(len(writes), 1)
            await asyncio.wait_for(app.session.timer, 10)
            self.assertIsNone(app.session.context)
            async with app.session.page() as p:
                self.assertEqual((await p.context.cookies(app.BASE))[0]["value"], "ok")
                await p.context.route("**/*", lambda r: r.fulfill(status=200, body="login"))
                with self.assertRaises(ValueError):
                    await app.open_editor(p, "../login")
            await app.session.close()

    async def test_optional_private_notes_and_french_form(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            app, "profile", return_value=Path(tmp)
        ), patch.object(app, "session", app.Session()):
            try:
                async with app.session.page() as p:
                    async def route(r):
                        await r.fulfill(content_type="text/html; charset=utf-8", body="""
                            <input id="name" value="Sortie">
                            <textarea name="description">En groupe</textarea>
                            <select name="visibility"><option value="1">Abonnés</option></select>
                        """)
                    await p.context.route("**/*", route)
                result = await app.get_strava_activity("21419712572")
                self.assertEqual(result, dict(title="Sortie", notes=None, description="En groupe",
                                              visibility="followers", unavailable_fields=["notes"]))
                async with app.session.page() as p:
                    await p.set_content("""<textarea placeholder="Notes privées"></textarea>
                        <textarea id="description">Public</textarea>""")
                    self.assertEqual(await app.read(p, ["notes"]), {"notes": ""})
            finally:
                await app.session.close()

    async def test_mentions_description_ignores_highlighter_and_private_notes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            app, "profile", return_value=Path(tmp)
        ):
            browser = app.Session()
            try:
                async with browser.page() as page:
                    await page.set_content("""<textarea id="private_note">Privé</textarea>
                        <div class="ActivityDescriptionEdit--mentions__highlighter--abc">
                            <span style="visibility:hidden">Ancien texte</span>
                        </div>
                        <textarea class="ActivityDescriptionEdit--mentions__input--xyz">🚀 Sortie
Deuxième ligne</textarea>""")
                    self.assertEqual(await app.read(page, ["description"]),
                                     {"description": "🚀 Sortie\nDeuxième ligne"})
                    await app.field(page, "description").fill("Nouveau texte")
                    self.assertEqual(await app.read(page, ["description", "notes"]),
                                     {"description": "Nouveau texte", "notes": "Privé"})
            finally:
                await browser.close()

    async def test_collapsed_visibility_radios(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            app, "profile", return_value=Path(tmp)
        ):
            browser = app.Session()
            try:
                async with browser.page() as page:
                    await page.set_content("""
                        <div aria-expanded="false" aria-controls="lv-activity[visibility]"
                             onclick="this.setAttribute('aria-expanded','true')">
                          Who can see
                          <ul id="lv-activity[visibility]">
                            <li><label><input type="radio" name="activity[visibility]"
                              value="everyone">Everyone <span>Details</span></label></li>
                            <li><label><input type="radio" name="activity[visibility]"
                              value="followers_only">Followers <span>Details</span></label></li>
                            <li><label><input type="radio" name="activity[visibility]"
                              value="only_me" checked>Only You</label></li>
                          </ul>
                        </div>
                        <style>
                          input {display:none}
                          [aria-expanded=false] li:not(:has(:checked)) {visibility:hidden}
                        </style>""")
                    await page.evaluate("""() => {
                        const menu = document.querySelector('[aria-expanded]');
                        menu.remove();
                        setTimeout(() => document.body.append(menu), 200);
                    }""")
                    self.assertEqual(await app.visibility_control(page), "only_me")
                    self.assertEqual(await page.locator('[aria-expanded=false]').count(), 1)
                    for key in ("followers", "everyone", "only_me"):
                        self.assertEqual(await app.visibility_control(page, key), key)
                        self.assertEqual(await app.visibility_control(page), key)
            finally:
                await browser.close()

    async def test_training_log(self):
        from strava_mcp import training
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            app, "profile", return_value=Path(tmp)
        ), patch.object(training, "session", app.Session()):
            try:
                async def route(r):
                    if r.request.url.endswith("training"):
                        await r.fulfill(content_type="text/html", body="""<script>
                            fetch('/athlete/training_activities?page=1')</script>
                            <button aria-label="Next" onclick="fetch('/athlete/training_activities?page=2')">Next</button>""")
                    else:
                        newer = dict(id=19, name="Test", type="AlpineSki", start_date="2026-01-03T07:30:00Z",
                                     distance_raw=25000, elapsed_time_raw=10000, private_note="not exported")
                        rows = [newer]
                        if r.request.url.endswith("page=2"):
                            rows.append(dict(newer, id=18, start_date="2026-01-01T10:00:00Z"))
                        await r.fulfill(json={"models": rows})
                async with training.session.page() as p:
                    await p.context.route("**/*", route)
                result = await training.recent_activities("2026-01-03")
                self.assertEqual(result["activities"][0]["id"], "19")
                self.assertNotIn("private_note", str(result))
                result = await app.list_strava_activities(limit=2)
                self.assertEqual(result["pages_checked"], 2)
                self.assertEqual([row["id"] for row in result["activities"]], ["19", "18"])
                self.assertEqual(result["activities"][0]["url"], app.BASE + "/activities/19")
                self.assertNotIn("private_note", str(result))
            finally:
                await training.session.close()
