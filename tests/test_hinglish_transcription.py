import unittest
import os
import re
import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import hinglish
import app


class HinglishTranscriptionNormalizationTests(unittest.TestCase):
    def test_preset_picker_exposes_curated_styles_and_restored_main_presets(self):
        presets = app.stylelib.load_presets()
        ids = [preset["id"] for preset in presets]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, [
            "torn_zine_cutout", "porcelain_editorial_ribbon",
            "holo_aura_pill", "velvet_spotlight_line",
            "dubai_luxury_stack", "crazy_sunset_stack", "special_real_estate",
        ])
        self.assertEqual(
            {preset["category"] for preset in presets},
            {"popular", "editorial", "neon", "real-estate", "viral"},
        )
        depth_styles = [preset for preset in presets if preset.get("behindPerson") or preset.get("depthAccent")]
        self.assertEqual(depth_styles, [])
        renderer_flags = ("tornZine", "porcelainRibbon", "holoAuraPill", "velvetSpotlight")
        for preset, flag in zip(presets, renderer_flags):
            self.assertTrue(preset.get(flag), preset["id"])
            self.assertTrue(preset.get("previewWord"))
            self.assertTrue(preset.get("highlightColor"))
        for removed_id in (
            "adaptive_estate_flex", "aurora_spatial_depth",
            "spatial_sandwich_syne", "real_estate_depth_split",
            "sufi_divine_depth", "noir_atelier", "prism_afterglow",
            "chrome_liquid_mercury", "side_by_side_depth", "split_frequency",
            "mono_impact", "lime_current", "pixel_afterhours", "rift_depth", "cobalt_signature",
        ):
            self.assertNotIn(removed_id, ids)
        self.assertNotIn("cobalt_archive", ids)
        self.assertNotIn("saffron_editorial", ids)
        source = json.loads((Path(app.__file__).parent / "static" / "duo_presets" / "duo_presets.json").read_text(encoding="utf-8"))
        source_by_id = {preset["id"]: preset for preset in source}
        for preset_id in ("dubai_luxury_stack", "crazy_sunset_stack"):
            self.assertEqual(presets[ids.index(preset_id)], source_by_id[preset_id])
        special = presets[ids.index("special_real_estate")]
        self.assertEqual(special["videoTemplate"], "specialRealEstate")
        self.assertEqual(special["position"], 0.50)

    def test_preset_cards_use_each_templates_accent_instead_of_shared_yellow_fallback(self):
        presets = app.stylelib.load_presets()
        for preset in presets:
            accent = preset.get("accent") or {}
            roles = preset.get("roles") or {}
            accent_role = roles.get("accent") or {}
            key = preset.get("key") or {}
            self.assertTrue(
                preset.get("highlightColor") or accent.get("color") or accent_role.get("color") or key.get("color"),
                f"{preset['id']} has no template accent for its preview",
            )

        app_js = (Path(app.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
        for preset_id in (
            "torn_zine_cutout", "porcelain_editorial_ribbon",
            "holo_aura_pill", "velvet_spotlight_line",
        ):
            self.assertIn(preset_id, app_js)
        self.assertIn("customPalette ? 0 : capIdx % palettes.length", app_js)
        self.assertGreaterEqual(app_js.count("preset.roles?.accent || preset.accent || {}"), 3)
        self.assertGreaterEqual(app_js.count("card.style.setProperty('--preset-accent', color);"), 2)
        self.assertNotIn("Yellow Box Pop", app_js)
        css = (Path(app.__file__).parent / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn("var(--preset-accent, #38BDF8)", css)
        self.assertIn("-webkit-line-clamp: 2", css)

    def test_dimension_story_has_independent_head_tracked_rendering(self):
        root = Path(app.__file__).parent
        app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
        styles_py = (root / "styles.py").read_text(encoding="utf-8")
        self.assertIn("function drawDimensionStoryReferencePass", app_js)
        self.assertIn("for (const char of word)", app_js)
        self.assertIn("lines.forEach((line, index)", app_js)
        self.assertIn("const requestedBaselineRatio = Math.max(0.08, Math.min(0.20, Number(st?.position) || 0.12));", app_js)
        self.assertIn("const bottomBaseline = Math.min(place.baseY, preferredBaseline);", app_js)
        self.assertIn("const isDimensionStory = S.style?.id === 'dimension_story';", app_js)
        self.assertIn("drawCanvasTypography(ctx, null, activeCap, words, t, S.style || {}, w, h, false, isShowAll, isPreview);", app_js)
        self.assertIn(
            "const isEdPreset = Boolean(S.style && (S.style.id === 'editorial_depth_stack' || S.style.id === 'spatial_sandwich_syne'));",
            app_js,
        )
        self.assertNotIn(
            "const isEdPreset = Boolean(S.style && (S.style.id === 'editorial_depth_stack' || S.style.id === 'spatial_sandwich_syne' || S.style.id === 'dimension_story'));",
            app_js,
        )
        self.assertNotIn('"spatial_sandwich_syne", "dimension_story"', styles_py)

    def test_browser_fallback_matches_server_preset_catalog(self):
        presets = app.stylelib.load_presets()
        app_js = (Path(app.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
        fallback_start = app_js.index("S.presets = [", app_js.index("if (!S.presets"))
        fallback_end = app_js.index("\n      ];", fallback_start)
        fallback_text = app_js[fallback_start:fallback_end]
        source_match = re.search(r"\.\.\.JSON\.parse\(String\.raw`(.*?)`\)", fallback_text, re.DOTALL)
        self.assertIsNotNone(source_match)
        full_fallback_presets = json.loads(source_match.group(1))
        fallback = {}
        for line in fallback_text.splitlines():
            id_match = re.search(r"\bid: '([^']+)'", line)
            if not id_match:
                continue
            preset_id = id_match.group(1)
            fields = {}
            for key in ("category", "badge", "previewWord", "layout", "animation", "highlightColor", "baseColor"):
                match = re.search(rf"\b{key}: '([^']*)'", line)
                fields[key] = match.group(1) if match else None
            for key in ("wordsPerCaption", "position"):
                match = re.search(rf"\b{key}: ([0-9.]+)", line)
                fields[key] = float(match.group(1)) if match else None
            fallback[preset_id] = fields
        for preset in full_fallback_presets:
            fallback[preset["id"]] = {
                key: preset.get(key)
                for key in ("category", "badge", "previewWord", "layout", "animation", "highlightColor", "baseColor", "wordsPerCaption", "position")
            }

        expected = {
            preset["id"]: {
                "category": preset.get("category"),
                "badge": preset.get("badge"),
                "previewWord": preset.get("previewWord"),
                "layout": preset.get("layout"),
                "animation": preset.get("animation"),
                "highlightColor": preset.get("highlightColor"),
                "baseColor": preset.get("baseColor"),
                "wordsPerCaption": float(preset["wordsPerCaption"]) if preset.get("wordsPerCaption") is not None else None,
                "position": float(preset["position"]) if preset.get("position") is not None else None,
            }
            for preset in presets
        }
        self.assertEqual(fallback, expected)

    def test_mobile_editor_tabs_route_through_the_canonical_dock_and_stay_visible(self):
        root = Path(app.__file__).parent
        app_js = (root / "static" / "app.js").read_text(encoding="utf-8")
        studio_js = (root / "static" / "moonshot_studio.js").read_text(encoding="utf-8")
        self.assertIn("if (dockTab) dockTab.click();", studio_js)
        self.assertNotIn("#drawerContent > .ms-panel", studio_js)
        self.assertNotIn("standardNav.classList.add('hidden')", app_js)

    def test_editor_navigation_exposes_only_the_four_core_panels(self):
        root = Path(app.__file__).parent
        template = (root / "templates" / "index.html").read_text(encoding="utf-8")
        dock = template[template.index('id="moonshotStudioDock"'):template.index('id="drawerContent"')]
        self.assertEqual(
            re.findall(r'data-ms-tab="([^"]+)"', dock),
            ["transcript", "style", "customize", "voice"],
        )
        self.assertNotIn('data-ms-tab="settings"', template)
        self.assertNotIn('id="settingsGeneral"', template)

    def test_elevenlabs_key_accepts_lowercase_render_variable_without_exposing_it(self):
        with patch.dict("os.environ", {"elevenlabs_api_key": "test-key-not-a-secret"}, clear=True):
            self.assertEqual(app.elevenlabs_api_key(), "test-key-not-a-secret")
            with app.app.test_client() as client:
                response = client.get("/api/transcription/providers")
            self.assertTrue(response.get_json()["elevenlabs_available"])
            self.assertNotIn(b"test-key-not-a-secret", response.data)

    @patch("app.transcribe_with_elevenlabs")
    def test_transcribe_route_uses_server_key_and_reports_elevenlabs_engine(self, transcribe):
        transcribe.return_value = (
            [(0.1, 0.4, "namaste"), (0.4, 0.8, "world")], None, "hin", True, False
        )
        fd, media_name = tempfile.mkstemp(suffix=".mp4", dir=app.WORK)
        os.close(fd)
        media_path = Path(media_name)
        try:
            with patch.dict(os.environ, {"elevenlabs_api_key": "server-test-key"}, clear=True):
                with app.app.test_client() as client:
                    response = client.post("/api/transcribe", json={
                        "filename": media_path.name,
                        "language": "hinglish",
                        "transcription_provider": "elevenlabs",
                    })
        finally:
            media_path.unlink(missing_ok=True)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["engine"], "ElevenLabs Scribe v3")
        self.assertEqual(response.get_json()["language"], "Hinglish")
        self.assertEqual(transcribe.call_args.args[1], "server-test-key")

    def test_transcribe_route_rejects_elevenlabs_when_server_key_is_missing(self):
        fd, media_name = tempfile.mkstemp(suffix=".mp4", dir=app.WORK)
        os.close(fd)
        media_path = Path(media_name)
        try:
            with patch.dict(os.environ, {}, clear=True):
                with app.app.test_client() as client:
                    response = client.post("/api/transcribe", json={
                        "filename": media_path.name,
                        "language": "hinglish",
                        "transcription_provider": "elevenlabs",
                    })
        finally:
            media_path.unlink(missing_ok=True)
        self.assertEqual(response.status_code, 503)
        self.assertIn("not configured", response.get_json()["error"])

    @patch("requests.post")
    @patch("app.subprocess.run")
    def test_groq_auto_detect_defaults_to_full_accuracy_model(self, run_ffmpeg, post):
        def create_audio(args, **kwargs):
            Path(args[-1]).touch()
            return Mock(returncode=0)

        run_ffmpeg.side_effect = create_audio
        provider_response = Mock()
        provider_response.ok = True
        provider_response.json.return_value = {
            "language": "en",
            "words": [{"word": "hello", "start": 0.1, "end": 0.4}],
        }
        post.return_value = provider_response

        fd, media_name = tempfile.mkstemp(suffix=".mp4", dir=app.WORK)
        os.close(fd)
        media_path = Path(media_name)
        try:
            with patch.dict(os.environ, {"GROQ_API_KEY": "test-groq-key"}, clear=True):
                with app.app.test_client() as client:
                    response = client.post("/api/transcribe", json={
                        "filename": media_path.name,
                        "language": "auto",
                        "transcription_provider": "groq",
                    })
        finally:
            media_path.unlink(missing_ok=True)

        self.assertEqual(response.status_code, 200, response.get_json())
        sent_data = post.call_args.kwargs["data"]
        self.assertIn(("model", "whisper-large-v3"), sent_data)

    def test_whisper_prompt_covers_sung_hinglish_lyrics_without_guessing(self):
        prompt = app.HINGLISH_WHISPER_PROMPT
        self.assertIn("गाने के lyrics", prompt)
        self.assertIn("दोहराए गए मुखड़े", prompt)
        self.assertIn("अनुमान से न भरें", prompt)

    @patch("requests.post")
    def test_elevenlabs_scribe_hinglish_keeps_word_timing_and_ignores_events(self, post):
        response = Mock()
        response.ok = True
        response.json.return_value = {
            "language_code": "hin",
            "words": [
                {"type": "word", "text": "नमस्ते", "start": 0.1, "end": 0.5},
                {"type": "word", "text": "world", "start": 0.5, "end": 0.8},
                {"type": "audio_event", "text": "music", "start": 0.8, "end": 1.0},
            ],
        }
        post.return_value = response
        words, status, language, is_hinglish, estimated_timing = app.transcribe_with_elevenlabs(
            Path(__file__), "test-key-not-a-secret", "hinglish", True
        )

        self.assertIsNone(status)
        self.assertEqual(language, "hin")
        self.assertTrue(is_hinglish)
        self.assertFalse(estimated_timing)
        self.assertEqual(words, [(0.1, 0.5, "namaste"), (0.5, 0.8, "world")])
        call = post.call_args
        self.assertEqual(call.args[0], "https://api.elevenlabs.io/v1/speech-to-text")
        self.assertEqual(call.kwargs["headers"], {"xi-api-key": "test-key-not-a-secret"})
        self.assertIn(("model_id", "scribe_v3"), call.kwargs["data"])
        self.assertIn(("language_code", "hin"), call.kwargs["data"])
        self.assertIn(("secondary_language_codes", "eng"), call.kwargs["data"])

    @patch("requests.post")
    def test_elevenlabs_empty_transcript_is_not_misreported_as_http_failure(self, post):
        response = Mock()
        response.ok = True
        response.json.return_value = {"language_code": "hin", "words": []}
        post.return_value = response

        words, status, language, is_hinglish, estimated_timing = app.transcribe_with_elevenlabs(
            Path(__file__), "test-key-not-a-secret", "hinglish", True
        )

        self.assertEqual(words, [])
        self.assertIsNone(status)
        self.assertEqual(language, "hin")
        self.assertTrue(is_hinglish)
        self.assertFalse(estimated_timing)

    @patch("app.probe", return_value={"duration": 2.0})
    @patch("requests.post")
    def test_elevenlabs_text_without_valid_word_times_is_kept_with_estimated_timing(self, post, _probe):
        response = Mock()
        response.ok = True
        response.json.return_value = {
            "language_code": "hin",
            "text": "नमस्ते world",
            "words": [
                {"type": "word", "text": "broken-time", "start": 0.5, "end": 0.2},
            ],
        }
        post.return_value = response

        words, status, language, is_hinglish, estimated_timing = app.transcribe_with_elevenlabs(
            Path(__file__), "test-key-not-a-secret", "hinglish", True
        )

        self.assertIsNone(status)
        self.assertEqual(language, "hin")
        self.assertTrue(is_hinglish)
        self.assertTrue(estimated_timing)
        self.assertEqual([word[2] for word in words], ["namaste", "world"])
        self.assertGreater(words[0][1], words[0][0])
        self.assertGreater(words[1][1], words[1][0])

    @patch("requests.post")
    @patch("app.subprocess.run")
    def test_groq_segment_recovery_reports_estimated_word_timing(self, run_ffmpeg, post):
        def create_audio(args, **kwargs):
            Path(args[-1]).touch()
            return Mock(returncode=0)

        run_ffmpeg.side_effect = create_audio
        provider_response = Mock()
        provider_response.ok = True
        provider_response.json.return_value = {
            "language": "en",
            "text": "hello there",
            "words": [],
            "segments": [{"start": 0.0, "end": 1.0, "text": "hello there", "words": []}],
        }
        post.return_value = provider_response

        fd, media_name = tempfile.mkstemp(suffix=".mp4", dir=app.WORK)
        os.close(fd)
        media_path = Path(media_name)
        try:
            with patch.dict(os.environ, {"GROQ_API_KEY": "test-groq-key"}, clear=True):
                with app.app.test_client() as client:
                    response = client.post("/api/transcribe", json={
                        "filename": media_path.name,
                        "language": "en",
                        "transcription_provider": "groq",
                    })
        finally:
            media_path.unlink(missing_ok=True)

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["timing_quality"], "estimated")
        self.assertEqual([word[2] for word in response.get_json()["words"]], ["hello", "there"])

    def test_corrects_observed_proper_noun_and_romanized_errors(self):
        self.assertEqual(hinglish.standardize_spelling("ashtavakr"), "Ashtavakra")
        self.assertEqual(hinglish.standardize_spelling("aashchary"), "aashcharya")
        self.assertEqual(hinglish.standardize_spelling("najron"), "nazron")
        self.assertEqual(hinglish.standardize_spelling("ijjat"), "izzat")

    def test_devanagari_transliteration_preserves_common_hindi_names(self):
        self.assertEqual(
            hinglish.devanagari_to_hinglish("अष्टावक्र, आश्चर्य, इज्जत"),
            "Ashtavakra, aashcharya, izzat",
        )

    def test_all_hinglish_fallbacks_get_the_same_romanization_and_spelling_cleanup(self):
        words = [(0.0, 0.4, "नमस्ते"), (0.4, 0.8, "ashtavakr"), (0.8, 1.0, " ")]
        self.assertEqual(
            app.normalize_hinglish_words(words),
            [(0.0, 0.4, "namaste"), (0.4, 0.8, "Ashtavakra")],
        )

    def test_spelling_correction_preserves_punctuation_and_case(self):
        self.assertEqual(hinglish.standardize_spelling("Ashtavakr,"), "Ashtavakra,")
        self.assertEqual(hinglish.standardize_spelling("NAJRON!"), "NAZRON!")
        self.assertEqual(hinglish.standardize_spelling("unknown?"), "unknown?")


if __name__ == "__main__":
    unittest.main()
