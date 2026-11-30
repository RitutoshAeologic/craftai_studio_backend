import io
import unittest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from app.main import app
from app.core.config import settings
from app.services.wallet_service import SupabaseWalletService
from app.services.generation_service import GenerationService


class TestSecurityAndWalletFixes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_production_auth_enforced_on_tools_vision_and_prompt(self):
        with patch.object(settings, "ENVIRONMENT", "production"):
            res_expand = self.client.post("/api/v1/prompt-engineering/expand", json={"raw_prompt": "neon cat"})
            self.assertEqual(res_expand.status_code, 401)

            res_delta = self.client.post(
                "/api/v1/prompt-engineering/chat-delta",
                json={"base_prompt": "cat", "user_instruction": "add hat", "turn_count": 1},
            )
            self.assertEqual(res_delta.status_code, 401)

            res_vision = self.client.post("/api/v1/vision-scan", json={"photo_url": "https://example.com/a.jpg"})
            self.assertEqual(res_vision.status_code, 401)

            res_tool = self.client.post("/api/v1/tools/upscale", json={"image_url": "https://example.com/a.jpg"})
            self.assertEqual(res_tool.status_code, 401)

            res_hist = self.client.get("/api/v1/tools/history?user_id=victim-id")
            self.assertEqual(res_hist.status_code, 401)

    def test_upload_reference_rejects_empty_file_with_400(self):
        res = self.client.post(
            "/api/v1/upload-reference",
            files={"file": ("empty.png", io.BytesIO(b""), "image/png")},
        )
        self.assertEqual(res.status_code, 400)

    def test_get_status_unknown_task_does_not_return_fake_image(self):
        res = self.client.get("/api/v1/generation/status/nonexistent_task_xyz_999")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "not_found")
        self.assertEqual(data["progress"], 0)
        self.assertIsNone(data["output_url"])

    async def test_wallet_get_balance_and_deduct_failure_safety(self):
        svc = SupabaseWalletService()

        # Real user get_balance must query Supabase wallets instead of falling off None
        mock_admin = MagicMock()
        mock_query = mock_admin.table.return_value.select.return_value.eq.return_value.single.return_value
        mock_query.execute.return_value = MagicMock(
            data={"free_daily_balance": 12.0, "purchased_balance": 30.0, "earned_royalty_balance": 5.0}
        )
        with patch("app.services.wallet_service.get_supabase_admin", return_value=mock_admin):
            bal = await svc.get_balance("11111111-1111-1111-1111-111111111111")
            self.assertEqual(bal["total_balance"], 42.0)
            self.assertEqual(bal["free_daily_balance"], 12.0)
            self.assertEqual(bal["purchased_balance"], 30.0)
            self.assertEqual(bal["earned_royalty_balance"], 5.0)

        # DB failure on deduct_credits must fail closed (success=False), never grant free credits
        with patch("app.services.wallet_service.get_supabase_admin", side_effect=RuntimeError("DB down")):
            deduct_res = await svc.deduct_credits("11111111-1111-1111-1111-111111111111", 5.0)
            self.assertFalse(deduct_res["success"])


if __name__ == "__main__":
    unittest.main()

