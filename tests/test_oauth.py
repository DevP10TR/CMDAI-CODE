"""Tests for OAuth account storage and /models provider exposure."""

from __future__ import annotations

from cmdai.core.oauth import OAuthManager


def test_oauth_add_list_models_and_remove(tmp_path):
    store = str(tmp_path / "oauth_accounts.json")
    mgr = OAuthManager(store_path=store)
    assert mgr.list_accounts() == []

    acc = mgr.add_account("openrouter_oauth", access_token="sk-or-test-123", label="My OpenRouter")
    assert acc.id.startswith("openrouter_oauth_")
    assert mgr.get_token_for_provider(acc.id) == "sk-or-test-123"
    assert mgr.get_token_for_provider("openrouter_oauth") == "sk-or-test-123"

    # Reload from disk
    mgr2 = OAuthManager(store_path=store)
    assert len(mgr2.list_accounts()) == 1
    providers = mgr2.as_model_providers()
    assert acc.id in providers
    assert "[OAuth]" in providers[acc.id]["name"]

    assert mgr2.remove_account(acc.id) is True
    assert mgr2.list_accounts() == []
