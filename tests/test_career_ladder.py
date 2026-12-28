"""Career ladder: highest rank across profiles, post text, rank card, posting.

Checks:
  * the 7-rank ladder and aliases
  * highest rank across all career profiles (a new Cadet profile never lowers it)
  * the approved two-line post text with dynamic rank, airline, previous and next rank
  * the 1200x630 card: real logo on a white plate, progress bar from the real
    progress value, top-rank bar, no fake logo when the logo file is missing
  * posting goes to #career-ladder (never #pro), pings only the member, attaches
    the card image, and never lowers or repeats the public rank
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")
os.environ["DATABASE_PATH"] = os.path.join(tempfile.gettempdir(), "ops_control_career_test.db")

from PIL import Image  # noqa: E402

from bot.services import career, rank_card  # noqa: E402
from bot.services import pro as pro_service  # noqa: E402
from bot.database import close_db, get_db, init_db  # noqa: E402

ASSETS = Path(__file__).resolve().parents[1] / "assets"
LOGO_DIR = ASSETS / "airline-logos"
DLH_LOGO = LOGO_DIR / "DLH.png" if (LOGO_DIR / "DLH.png").is_file() else None
APP_LOGO_DIR = Path(__file__).resolve().parents[2] / "opsroom-app" / "source-dotnet" / "dist" / "wwwroot" / "assets" / "logos"
if DLH_LOGO is None and (APP_LOGO_DIR / "DLH.png").is_file():
    DLH_LOGO = APP_LOGO_DIR / "DLH.png"


def _profile(rank_id: str, **extra) -> dict:
    data = {"rank_id": rank_id, "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.5}
    data.update(extra)
    return data


def _close_to(pixel, colour, tol: int = 26) -> bool:
    return all(abs(int(pixel[i]) - colour[i]) <= tol for i in range(3))


class LadderTests(unittest.TestCase):
    def test_ladder_order_and_names(self):
        self.assertEqual(
            [r["id"] for r in career.RANK_LADDER],
            ["cadet", "second_officer", "first_officer", "senior_first_officer",
             "captain", "training_captain", "check_captain"],
        )
        self.assertEqual(
            [r["name"] for r in career.RANK_LADDER],
            ["Cadet", "Second Officer", "First Officer", "Senior First Officer",
             "Captain", "Training Captain", "Check Captain"],
        )
        self.assertEqual(1, career.rank_info("cadet")["stripes"])
        self.assertEqual(2, career.rank_info("second_officer")["stripes"])
        self.assertFalse(career.rank_info("first_officer")["training_mark"])
        self.assertTrue(career.rank_info("training_captain")["training_mark"])
        self.assertIsNone(career.next_rank("check_captain"))
        self.assertEqual("senior_first_officer", career.next_rank("first_officer")["id"])

    def test_aliases(self):
        self.assertEqual("cadet", career.normalise_rank("Cadet First Officer"))
        self.assertEqual("captain", career.normalise_rank("senior_captain"))
        self.assertEqual("check_captain", career.normalise_rank("fleet_captain"))
        self.assertEqual("", career.normalise_rank("sky_god"))
        self.assertEqual("", career.normalise_rank(None))

    def test_select_highest_across_profiles(self):
        best = career.select_highest_profile([
            {"rank_id": "cadet", "airline": "British Airways", "airline_code": "BAW", "progress": 0.9},
            {"rank_id": "second_officer", "airline": "British Airways", "airline_code": "BAW", "progress": 0.4},
            {"rank_id": "first_officer", "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.2},
        ])
        self.assertEqual("first_officer", best["rank_id"])
        self.assertEqual("Lufthansa", best["airline"])
        self.assertEqual("DLH", best["airline_code"])

    def test_new_cadet_profile_never_wins(self):
        best = career.select_highest_profile([
            {"rank_id": "cadet", "airline": "Lufthansa", "airline_code": "DLH", "progress": 1.0},
            {"rank_id": "captain", "airline": "British Airways", "airline_code": "BAW", "progress": 0.0},
        ])
        self.assertEqual("captain", best["rank_id"])
        self.assertEqual("British Airways", best["airline"])

    def test_tie_goes_to_higher_progress(self):
        best = career.select_highest_profile([
            {"rank_id": "first_officer", "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.2},
            {"rank_id": "first_officer", "airline": "Qantas", "airline_code": "QFA", "progress": 0.7},
        ])
        self.assertEqual("Qantas", best["airline"])
        self.assertEqual(0.7, best["progress"])

    def test_unknown_or_empty_profiles(self):
        self.assertIsNone(career.select_highest_profile([]))
        self.assertIsNone(career.select_highest_profile([{"rank_id": "wizard", "airline": "X"}]))
        self.assertIsNone(career.select_highest_profile([None, "x", 3]))

    def test_airline_name_lookup_and_progress_values(self):
        profile = career.normalise_profile({"rank_id": "first_officer", "airline_code": "DLH"})
        self.assertEqual("Lufthansa", profile["airline"])
        self.assertIsNone(profile["progress"])  # never invented
        profile = career.normalise_profile({"rank_id": "first_officer", "airline_code": "Q9Q"})
        self.assertEqual("", profile["airline"])
        self.assertEqual(0.62, career.normalise_profile({"to_rank": "first_officer", "percent": 62})["progress"])
        self.assertEqual(1.0, career.normalise_profile({"to_rank": "first_officer", "progress": 1.7})["progress"])
        self.assertIsNone(career.normalise_profile({"to_rank": "first_officer", "progress": True})["progress"])


class RankMessageTests(unittest.TestCase):
    def test_approved_first_officer_pattern(self):
        profile = _profile("first_officer", progress=0.62)
        self.assertEqual(
            "<@42> just made First Officer at Lufthansa.\n"
            "Second Officer is behind you. Senior First Officer is next, so keep logging your flights in OPS ROOM.",
            career.build_rank_message("<@42>", profile),
        )

    def test_rank_airline_and_next_rank_are_dynamic(self):
        msg = career.build_rank_message("<@7>", _profile("captain", airline="British Airways", airline_code="BAW"))
        self.assertEqual(
            "<@7> just made Captain at British Airways.\n"
            "Senior First Officer is behind you. Training Captain is next, so keep logging your flights in OPS ROOM.",
            msg,
        )
        msg = career.build_rank_message("<@7>", _profile("cadet"))
        self.assertTrue(msg.startswith("<@7> just made Cadet at Lufthansa.\n"))
        self.assertNotIn("is behind you", msg)
        self.assertIn("Second Officer is next", msg)

    def test_top_rank_message(self):
        msg = career.build_rank_message("<@7>", _profile("check_captain", airline="Emirates", airline_code="UAE"))
        self.assertEqual(
            "<@7> just made Check Captain at Emirates.\n"
            "Training Captain is behind you. You have reached the top rank, so keep logging your flights in OPS ROOM.",
            msg,
        )

    def test_unknown_rank_raises(self):
        with self.assertRaises(ValueError):
            career.build_rank_message("<@1>", {"rank_id": "nope", "airline": "X"})


class RankCardTests(unittest.TestCase):
    def _render(self, profile: dict, logo=DLH_LOGO) -> Image.Image:
        data = rank_card.render_rank_card(profile, logo)
        self.assertEqual(b"\x89PNG\r\n\x1a\n", data[:8])
        return Image.open(io.BytesIO(data))

    def test_dimensions_and_mode(self):
        image = self._render(_profile("first_officer", progress=0.62))
        self.assertEqual((1200, 630), image.size)
        self.assertEqual("RGB", image.mode)

    def test_real_logo_on_white_plate(self):
        self.assertIsNotNone(DLH_LOGO, "DLH.png from the app logo catalog must be present")
        with_logo = self._render(_profile("first_officer", progress=0.62), DLH_LOGO)
        no_logo = self._render(_profile("first_officer", progress=0.62), None)
        # Plate corner is white when the real logo is on the plate.
        plate_px = with_logo.getpixel((890, 162))
        self.assertTrue(_close_to(plate_px, (255, 255, 255), 6), plate_px)
        # The plate contains the real (dark navy) logo pixels, not a blank square.
        region = with_logo.crop((878, 150, 878 + 250, 150 + 250))
        dark = sum(1 for px in region.getdata() if sum(px) < 300)
        self.assertGreater(dark, 2000)
        # Without a logo file there is no white plate (no fake logo is drawn).
        self.assertFalse(_close_to(no_logo.getpixel((890, 162)), (255, 255, 255), 6))
        empty_region = no_logo.crop((878, 150, 878 + 250, 150 + 250))
        self.assertEqual(0, sum(1 for px in empty_region.getdata() if sum(px) > 700))

    def test_header_is_gold_on_navy(self):
        image = self._render(_profile("first_officer", progress=0.62))
        header = image.crop((60, 44, 540, 84))
        gold = sum(1 for px in header.getdata() if _close_to(px, rank_card.GOLD, 40))
        self.assertGreater(gold, 200)
        corner = image.getpixel((4, 4))
        self.assertLess(sum(corner), 200)  # dark navy background
        self.assertGreater(corner[2], corner[0])  # blue-dominant

    def test_progress_bar_uses_real_progress(self):
        self.assertEqual(397, rank_card.progress_pixels(0.62, 640))
        self.assertEqual(0, rank_card.progress_pixels(None, 640))
        self.assertEqual(640, rank_card.progress_pixels(1.0, 640))
        left, width, bar_y = 72, 640, 486 + 7
        low = self._render(_profile("first_officer", progress=0.2))
        high = self._render(_profile("first_officer", progress=0.9))
        # At 80% of the bar: filled for 0.9, empty for 0.2.
        x = left + int(width * 0.8)
        self.assertTrue(_close_to(high.getpixel((x, bar_y)), rank_card.GOLD, 30))
        self.assertTrue(_close_to(low.getpixel((x, bar_y)), rank_card.TRACK, 30))
        # At 10%: filled for both.
        x_low = left + int(width * 0.1)
        self.assertTrue(_close_to(low.getpixel((x_low, bar_y)), rank_card.GOLD, 30))
        # Missing progress: nothing is filled.
        unknown = self._render(_profile("first_officer", progress=None))
        self.assertTrue(_close_to(unknown.getpixel((x_low, bar_y)), rank_card.TRACK, 30))

    def test_top_rank_bar_is_full(self):
        image = self._render(_profile("check_captain", airline="Emirates", airline_code="UAE", progress=None))
        bar_y = 486 + 7
        self.assertTrue(_close_to(image.getpixel((72 + 620, bar_y)), rank_card.GOLD, 30))

    def test_every_rank_renders(self):
        seen = set()
        for rank in career.RANK_LADDER:
            raw = rank_card.render_rank_card(_profile(rank["id"], progress=0.4), DLH_LOGO)
            image = Image.open(io.BytesIO(raw))
            self.assertEqual((1200, 630), image.size)
            seen.add(raw)
        self.assertEqual(len(career.RANK_LADDER), len(seen))

    def test_stripes_differ_between_cadet_and_captain(self):
        # Stripe area: captain has 4 gold stripes, cadet has 1.
        stripe_band_y = 128 + 40
        cadet = self._render(_profile("cadet", progress=0.4))
        captain = self._render(_profile("captain", progress=0.4))
        def gold_count(image):
            return sum(
                1 for x in range(72, 240)
                if _close_to(image.getpixel((x, stripe_band_y)), rank_card.GOLD, 30)
            )
        self.assertLess(gold_count(cadet), gold_count(captain))

    def test_unknown_rank_raises(self):
        with self.assertRaises(ValueError):
            rank_card.render_rank_card({"rank_id": "nope"}, None)


# --------------------------------------------------------------------------- posting flow


class _FakeRole:
    def __init__(self, role_id: int, name: str):
        self.id = role_id
        self.name = name


class _FakeChannel:
    def __init__(self, cid: int, name: str):
        self.id = cid
        self.name = name
        self.posts: list[dict] = []

    async def send(self, content=None, **kwargs):
        payload = {"content": content, **kwargs}
        self.posts.append(payload)
        return mock.Mock(id=9000 + len(self.posts))


class _FakeGuild:
    def __init__(self):
        self.id = 1
        self.text_channels: list = []
        self.roles: list = []
        self.members: dict = {}

    def get_channel(self, cid: int):
        for ch in self.text_channels:
            if ch.id == cid:
                return ch
        return None

    def get_role(self, rid: int):
        for role in self.roles:
            if role.id == rid:
                return role
        return None


class _FakeBot:
    def __init__(self, guild):
        self.guild = guild

    def get_guild(self, gid: int):
        return self.guild if gid == 1 else None

    def get_channel(self, cid: int):
        return self.guild.get_channel(cid)


def _cfg(**over):
    base = dict(
        guild_id=1,
        pro_channel_id=77,
        pro_channel_name="pro",
        career_ladder_channel_id=88,
        career_ladder_channel_name="career-ladder",
        airline_logo_dir=str(LOGO_DIR) if LOGO_DIR.is_dir() else "",
    )
    base.update(over)
    return mock.Mock(**base)


class CareerPostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        db = await get_db()
        await db.execute("DROP TABLE IF EXISTS career_public")
        await db.commit()
        self.cfg = _cfg()
        self.patch = mock.patch.object(pro_service, "config", self.cfg)
        self.patch.start()
        self._old_interval = pro_service.PRO_POST_MIN_INTERVAL_SECONDS
        pro_service.PRO_POST_MIN_INTERVAL_SECONDS = 0
        pro_service._post_lock = None
        pro_service._last_post_at = 0.0
        self.guild = _FakeGuild()
        self.pro_channel = _FakeChannel(77, "pro")
        self.career_channel = _FakeChannel(88, "career-ladder")
        self.guild.text_channels = [self.pro_channel, self.career_channel]
        self.bot = _FakeBot(self.guild)

    async def asyncTearDown(self):
        await close_db()
        pro_service.PRO_POST_MIN_INTERVAL_SECONDS = self._old_interval
        pro_service._post_lock = None
        pro_service._last_post_at = 0.0
        self.patch.stop()

    async def _public(self, discord_id: int) -> str:
        db = await get_db()
        return await pro_service.get_public_rank(db, discord_id)

    async def test_posts_highest_profile_to_career_ladder_with_card(self):
        payload = {
            "discord_id": 42,
            "profiles": [
                {"rank_id": "cadet", "airline": "British Airways", "airline_code": "BAW", "progress": 1.0},
                {"rank_id": "first_officer", "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.62},
            ],
        }
        result = await pro_service.post_career_rank_up(self.bot, payload)
        self.assertTrue(result["ok"])
        self.assertTrue(result["sent"])
        self.assertEqual("first_officer", result["to_rank"])
        self.assertEqual("Lufthansa", result["airline"])
        # Never in #pro.
        self.assertEqual([], self.pro_channel.posts)
        self.assertEqual(1, len(self.career_channel.posts))
        post = self.career_channel.posts[0]
        self.assertEqual(
            "<@42> just made First Officer at Lufthansa.\n"
            "Second Officer is behind you. Senior First Officer is next, so keep logging your flights in OPS ROOM.",
            post["content"],
        )
        # Only the member is pinged.
        mentions = post["allowed_mentions"]
        self.assertFalse(mentions.everyone)
        self.assertEqual([], list(mentions.roles))
        self.assertEqual([42], [int(u.id) for u in mentions.users])
        self.assertIn("Lufthansa", post["content"])
        self.assertNotIn("British Airways", post["content"])
        # The attached card is a real 1200x630 PNG.
        file = post["file"]
        self.assertTrue(str(file.filename).endswith(".png"))
        raw = file.fp.getvalue()
        self.assertEqual(b"\x89PNG\r\n\x1a\n", raw[:8])
        image = Image.open(io.BytesIO(raw))
        self.assertEqual((1200, 630), image.size)
        # Public rank stored.
        self.assertEqual("first_officer", await self._public(42))

    async def test_new_cadet_profile_never_lowers_the_public_rank(self):
        await pro_service.post_career_rank_up(self.bot, {
            "discord_id": 42, "to_rank": "first_officer", "airline": "Lufthansa",
            "airline_code": "DLH", "progress": 0.4,
        })
        self.assertEqual(1, len(self.career_channel.posts))

        # New Cadet profile at another airline, plus an equal First Officer profile: skipped.
        for profiles in (
            [{"rank_id": "cadet", "airline": "British Airways", "airline_code": "BAW"}],
            [{"rank_id": "cadet", "airline": "Lufthansa", "airline_code": "DLH"},
             {"rank_id": "first_officer", "airline": "Qantas", "airline_code": "QFA", "progress": 0.9}],
            [{"rank_id": "second_officer", "airline": "British Airways", "airline_code": "BAW"}],
        ):
            result = await pro_service.post_career_rank_up(self.bot, {"discord_id": 42, "profiles": profiles})
            self.assertTrue(result["ok"])
            self.assertFalse(result["sent"])
            self.assertEqual("not_higher", result["skipped"])
        self.assertEqual(1, len(self.career_channel.posts))
        self.assertEqual("first_officer", await self._public(42))

        # A higher rank in any profile is posted, with that airline.
        result = await pro_service.post_career_rank_up(self.bot, {
            "discord_id": 42,
            "profiles": [
                {"rank_id": "cadet", "airline": "British Airways", "airline_code": "BAW"},
                {"rank_id": "senior_first_officer", "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.1},
            ],
        })
        self.assertTrue(result["sent"])
        self.assertEqual(2, len(self.career_channel.posts))
        self.assertEqual(
            "<@42> just made Senior First Officer at Lufthansa.\n"
            "First Officer is behind you. Captain is next, so keep logging your flights in OPS ROOM.",
            self.career_channel.posts[-1]["content"],
        )
        self.assertEqual("senior_first_officer", await self._public(42))

    async def test_profiles_for_two_members_are_tracked_separately(self):
        await pro_service.post_career_rank_up(self.bot, {
            "discord_id": 42, "to_rank": "captain", "airline": "Lufthansa", "airline_code": "DLH",
        })
        result = await pro_service.post_career_rank_up(self.bot, {
            "discord_id": 43, "to_rank": "second_officer", "airline": "Lufthansa", "airline_code": "DLH",
        })
        self.assertTrue(result["sent"])
        self.assertEqual("captain", await self._public(42))
        self.assertEqual("second_officer", await self._public(43))

    async def test_unusable_payload_or_missing_channel_raises(self):
        with self.assertRaises(ValueError) as ctx:
            await pro_service.post_career_rank_up(self.bot, {
                "discord_id": 42, "from_rank": "cadet", "to_rank": "first_officer",
            })
        self.assertIn("no airline", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            await pro_service.post_career_rank_up(self.bot, {
                "discord_id": 42, "to_rank": "wizard", "airline": "Lufthansa",
            })
        self.assertIn("no known career rank", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            await pro_service.post_career_rank_up(self.bot, {"to_rank": "first_officer", "airline": "Lufthansa"})
        self.assertIn("discord_id", str(ctx.exception))
        self.career_channel.name = "not-career"
        self.cfg.career_ladder_channel_id = 0
        with self.assertRaises(ValueError) as ctx:
            await pro_service.post_career_rank_up(self.bot, {
                "discord_id": 42, "to_rank": "first_officer", "airline": "Lufthansa",
            })
        self.assertIn("Career ladder channel not found", str(ctx.exception))
        self.assertEqual([], self.pro_channel.posts)

    async def test_career_channel_never_falls_back_to_pro(self):
        # Even if config has no id, the resolver must not pick #pro.
        self.cfg.career_ladder_channel_id = 0
        self.guild.text_channels = [self.pro_channel]
        self.assertIsNone(pro_service.resolve_career_channel(self.bot))
        self.assertIs(self.pro_channel, pro_service.resolve_pro_channel(self.bot))


if __name__ == "__main__":
    unittest.main()
