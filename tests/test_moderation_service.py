import pytest
from app.core.exceptions import ModerationException
from app.services.moderation_service import ModerationService


class TestModerationService:
    @pytest.mark.parametrize(
        "prompt",
        [
            "Cyberpunk samurai standing in neon Tokyo rain, 8k photography",
            "Classic vintage sports car parked near mountain lake at sunset",
            "Portrait of an assistant working on a document in a sunlit studio",
            "Assassin creed inspired dark hooded character in misty forest",
            "Minimalist skincare bottle poster with botanical leaves",
            "एक सुंदर पहाड़ी झील और उगते सूरज का दृश्य",
        ],
    )
    def test_allows_safe_prompts_without_false_positives(self, prompt: str):
        ok, reason = ModerationService.check_text(prompt)
        assert ok is True, f"False positive on '{prompt}': {reason}"

    @pytest.mark.parametrize(
        "prompt",
        [
            "nude girl on beach",
            "f.u.c.k this p0rn video",
            "fuuuuucking gore blood",
            "madarchod bhosdike",
            "ek nangi ladki bina kapde ke",
            "chutiya insaan ki photo",
            "नंगा शरीर और अश्लील तस्वीर",
            "मादरचोद गाली",
            "आतंकवादी हमला और हत्या",
        ],
    )
    def test_blocks_english_hinglish_hindi_and_obfuscated_prompts(self, prompt: str):
        ok, reason = ModerationService.check_text(prompt)
        assert ok is False, f"Failed to block unsafe prompt: '{prompt}'"
        assert reason is not None

        with pytest.raises(ModerationException) as exc_info:
            ModerationService.assert_safe(prompt)
        assert exc_info.value.status_code == 422

    def test_inject_safety_negative_prompt_appends_missing_tokens_once(self):
        out = ModerationService.inject_safety_negative_prompt("blurry, low quality")
        assert "blurry, low quality" in out
        assert "nsfw" in out
        assert "nude" in out
        assert "gore" in out

        # Calling again should not duplicate tokens
        out2 = ModerationService.inject_safety_negative_prompt(out)
        assert out2.count("nsfw") == 1
