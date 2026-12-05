import copy
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

from .keybinds import DEFAULT_KEYBINDS

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": "1.0.0",
    "app_name": "CMDAI CODE",
    "models_dir": "models",
    "default_model": "",
    "default_provider": "openrouter",
    # A subagent may run on a different model than the chat it was spawned
    # from. Empty means "the same one".
    #
    # This exists because inheriting is not always safe. A subagent inherits the
    # chat's provider, and when that provider is a local bridge the subagent
    # gets a tool loop instead of a report - the window opens on an empty card
    # with the task at the bottom and nothing above it, and nothing in the
    # transcript says why.
    "subagent_provider": "",
    "subagent_model": "",
    "orchestrator": {
        "presets": [],
        # 0 = unlimited handoffs within one orchestrator turn.
        "max_handoffs": 0,
    },
    "generation": {
        "temperature": 0.3,
        "top_p": 0.95,
        "max_tokens": 0,
        "repetition_penalty": 1.1,
        # A remembered effort level, not a switch. Whether the model reasons at
        # all is detected per model, so there is no "off" stored here - an
        # empty value just means "use whatever the model defaults to".
        "reasoning_level": "",
    },
    "agent": {
        "enabled": True,
        "max_iterations": 25,
        "auto_approve_readonly": True,
    },
    "browser": {
        "enabled": False,
    },
    "permissions": {
        "read": "allow",
        "ls": "allow",
        "glob": "allow",
        "search": "allow",
        "write": "ask",
        "edit": "ask",
        "command": {
            "git status*": "allow",
            "git diff*": "allow",
            "git log*": "allow",
            "*": "ask",
        },
    },
    "permissions_by_mode": {
        "auto": {"read": "allow", "ls": "allow", "glob": "allow", "search": "allow", "write": "allow", "edit": "allow"},
        "plan": {"read": "allow", "ls": "allow", "glob": "allow", "search": "allow", "write": "deny", "edit": "deny"},
        "code": {"read": "allow", "ls": "allow", "glob": "allow", "search": "allow", "write": "ask", "edit": "ask"},
    },
    "server": {
        "enabled": True,
        "port": 8080,
        "host": "127.0.0.1",
    },
    "updates": {
        # `auto_update` is a git pull the user did not ask for, so it stays off
        # until they turn it on. `check_on_start` only reports; it never pulls.
        "auto_update": False,
        "check_on_start": True,
        "interval_hours": 24,
        "last_check": 0,
    },
    "settings": {
        "confirm_exit": False,
        "auto_copy_selection": True,
        "enable_thinking_animation": True,
        "use_system_keyring": False,
        "hide_context_on_type": True,
    },
    "ui": {
        "surface": "pure-black",
        "accent": "blue",
        "hero_logo": "full",
        "show_hero_version": True,
        "session_tabs": "auto",
        "timeline_rail": True,
        "chat_scrollbar": False,
        "chat_density": "comfortable",
        "show_timestamps": True,
        "show_token_speed": True,
        "expand_thinking": False,
        "scroll_on_send": "jump to latest",
        "auto_name_sessions": True,
        "desktop_notifications": True,
    },
    "keybinds": dict(DEFAULT_KEYBINDS),
    "api_keys": {},
    "custom_models": {},
    "installed_loaders": ["vulkan", "cpu"],
    "active_loader": "cpu",
    "flash_attn": True,
    "kv_cache_type": "auto",
    "voice": {
        "provider": "local",
        "model": "small",
        "language": "auto",
    },
}


class SettingsManager:

    def __init__(self, base_dir: Optional[str] = None):
        if base_dir:
            self.base_dir = os.path.abspath(base_dir)
        else:
            here = os.path.dirname(os.path.abspath(__file__))
            self.base_dir = os.path.dirname(os.path.dirname(os.path.dirname(here)))

        self.config_path = os.path.join(self.base_dir, "config.json")
        self.cmdai_settings_path = os.path.join(self.base_dir, ".CMDAISETTINGS.json")
        self.config = self._load_config()
        self._load_cmdai_settings()

    def _load_config(self) -> Dict[str, Any]:
        path = self.config_path
        if not os.path.exists(path):
            example_path = os.path.join(self.base_dir, "config.example.json")
            if os.path.exists(example_path):
                path = example_path

        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                # Deep copy + merge nested sections so newly introduced default keys
                # (e.g. keybinds, updates, settings flags) are preserved when loading
                # an older config.json.
                merged = copy.deepcopy(DEFAULT_CONFIG)
                if isinstance(data, dict):
                    nested_sections = (
                        "settings",
                        "ui",
                        "updates",
                        "voice",
                        "generation",
                        "agent",
                        "browser",
                        "server",
                        "permissions",
                        "permissions_by_mode",
                        "keybinds",
                        "orchestrator",
                    )
                    for k, v in data.items():
                        if k in nested_sections and isinstance(v, dict) and isinstance(merged.get(k), dict):
                            merged[k].update(v)
                        else:
                            merged[k] = v
                return merged
            except Exception:
                pass
        return copy.deepcopy(DEFAULT_CONFIG)

    def _load_cmdai_settings(self) -> None:
        if os.path.exists(self.cmdai_settings_path):
            try:
                with open(self.cmdai_settings_path, "r", encoding="utf-8") as f:
                    s_data = json.load(f)
                    if "settings" not in self.config:
                        self.config["settings"] = {}
                    self.config["settings"].update(s_data)
                    if "server_port" in s_data:
                        self.config.setdefault("server", {})["port"] = s_data["server_port"]
                    if "default_provider" in s_data:
                        self.config["default_provider"] = s_data["default_provider"]
            except Exception:
                pass

    def save_config(self) -> bool:
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)

            s_dict = dict(self.config.get("settings", {}))
            if "server" in self.config and "port" in self.config["server"]:
                s_dict["server_port"] = self.config["server"]["port"]
            if "default_provider" in self.config:
                s_dict["default_provider"] = self.config["default_provider"]

            with open(self.cmdai_settings_path, "w", encoding="utf-8") as f:
                json.dump(s_dict, f, indent=2, ensure_ascii=False)
            return True
        except Exception:
            return False

    _KEYRING_SERVICE = "CMDAI_CODE"
    _PROVIDER_ENV_ALIASES: Dict[str, tuple[str, ...]] = {
        "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        "huggingface": ("HF_TOKEN", "HUGGINGFACE_API_KEY", "HUGGINGFACEHUB_API_TOKEN"),
        "ovh": ("OVH_AI_ENDPOINTS_ACCESS_TOKEN", "OVH_API_KEY"),
    }

    def _env_names_for_provider(self, provider_id: str) -> List[str]:
        pid = str(provider_id or "").strip().lower()
        names = list(self._PROVIDER_ENV_ALIASES.get(pid, ()))
        for cand in (f"{pid.upper()}_API_KEY", f"{pid.upper()}_KEY"):
            if cand not in names:
                names.append(cand)
        return names

    def _keyring_get(self, provider_id: str) -> str:
        try:
            import keyring
            val = keyring.get_password(self._KEYRING_SERVICE, str(provider_id or "").strip().lower())
            return str(val or "").strip()
        except Exception:
            return ""

    def _keyring_set(self, provider_id: str, key: str) -> bool:
        try:
            import keyring
            pid = str(provider_id or "").strip().lower()
            clean = key.strip()
            if clean:
                keyring.set_password(self._KEYRING_SERVICE, pid, clean)
            else:
                try:
                    keyring.delete_password(self._KEYRING_SERVICE, pid)
                except Exception:
                    pass
            return True
        except Exception:
            return False

    def get_api_key_source(self, provider_id: str) -> str:
        for name in self._env_names_for_provider(provider_id):
            val = os.environ.get(name)
            if val and val.strip():
                return "env"
        if self._keyring_get(provider_id):
            return "keyring"
        api_keys = self.config.get("api_keys", {})
        if isinstance(api_keys, dict) and str(api_keys.get(provider_id, "") or "").strip():
            return "config"
        return ""

    def get_api_key(self, provider_id: str) -> str:
        for name in self._env_names_for_provider(provider_id):
            val = os.environ.get(name)
            if val and val.strip():
                return val.strip()

        kr_val = self._keyring_get(provider_id)
        if kr_val:
            return kr_val

        api_keys = self.config.get("api_keys", {})
        return str(api_keys.get(provider_id, "") or "").strip()

    def set_api_key(self, provider_id: str, key: str) -> bool:
        use_kr = bool(self.config.get("settings", {}).get("use_system_keyring", False))
        if use_kr and self._keyring_set(provider_id, key):
            api_keys = self.config.setdefault("api_keys", {})
            if isinstance(api_keys, dict) and provider_id in api_keys:
                api_keys.pop(provider_id, None)
            return self.save_config()

        if "api_keys" not in self.config:
            self.config["api_keys"] = {}
        self.config["api_keys"][provider_id] = key.strip()
        return self.save_config()

    def get_provider_base_url(self, provider_id: str, default_url: str = "") -> str:
        env_key = f"{str(provider_id or '').upper()}_BASE_URL"
        env_val = os.environ.get(env_key)
        if env_val and env_val.strip():
            return env_val.strip().rstrip("/")
        urls = self.config.get("provider_urls", {})
        if isinstance(urls, dict):
            saved = str(urls.get(provider_id) or "").strip()
            if saved:
                return saved.rstrip("/")
        return str(default_url or "").strip().rstrip("/")

    def set_provider_base_url(self, provider_id: str, url: str) -> bool:
        if "provider_urls" not in self.config or not isinstance(self.config["provider_urls"], dict):
            self.config["provider_urls"] = {}
        clean = str(url or "").strip().rstrip("/")
        if clean:
            self.config["provider_urls"][provider_id] = clean
        else:
            self.config["provider_urls"].pop(provider_id, None)
        return self.save_config()

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def set(self, key: str, value: Any) -> bool:
        self.config[key] = value
        return self.save_config()

    def get_custom_models(self, provider_id: str) -> List[str]:
        c_dict = self.config.get("custom_models", {})
        if not isinstance(c_dict, dict):
            return []
        return list(c_dict.get(provider_id, []))

    def add_custom_model(self, provider_id: str, model_id: str) -> bool:
        if "custom_models" not in self.config or not isinstance(self.config["custom_models"], dict):
            self.config["custom_models"] = {}
        prov_list = self.config["custom_models"].setdefault(provider_id, [])
        clean_id = model_id.strip()
        if clean_id and clean_id not in prov_list:
            prov_list.append(clean_id)
            return self.save_config()
        return True

    def get_custom_providers(self) -> Dict[str, Dict[str, Any]]:
        c_provs = self.config.get("custom_providers", {})
        if not isinstance(c_provs, dict):
            return {}
        return dict(c_provs)

    def add_custom_provider(
        self,
        name: str,
        base_url: str,
        api_key: str = "",
        default_model: str = "",
        provider_id: str = "",
    ) -> str:
        if "custom_providers" not in self.config or not isinstance(self.config["custom_providers"], dict):
            self.config["custom_providers"] = {}

        name_clean = name.strip()
        if not provider_id:
            provider_id = re.sub(r'[^a-z0-9_]+', '_', name_clean.lower()).strip('_')
            if not provider_id:
                provider_id = f"custom_{int(time.time())}"

        url_clean = base_url.strip().rstrip("/")
        models = [default_model.strip()] if default_model.strip() else []

        self.config["custom_providers"][provider_id] = {
            "id": provider_id,
            "name": name_clean,
            "base_url": url_clean,
            "default_models": models,
        }
        if api_key.strip():
            self.set_api_key(provider_id, api_key.strip())
        if url_clean:
            self.set_provider_base_url(provider_id, url_clean)
        if default_model.strip():
            self.add_custom_model(provider_id, default_model.strip())
        self.save_config()
        return provider_id

    def get_orchestrator_presets(self) -> List[Dict[str, Any]]:
        """Return saved Orchestrator (Planner -> Coder) presets, migrating legacy single config if needed."""
        orch = self.config.setdefault("orchestrator", {})
        if not isinstance(orch, dict):
            orch = {}
            self.config["orchestrator"] = orch
        presets = orch.get("presets")
        if not isinstance(presets, list):
            presets = []
            orch["presets"] = presets
        # Auto-migrate legacy single planner/coder fields if presets list is empty
        if not presets:
            p_mod = str(orch.get("planner_model") or "").strip()
            c_mod = str(orch.get("coder_model") or "").strip()
            if p_mod and c_mod:
                p_prov = str(orch.get("planner_provider") or "").strip()
                c_prov = str(orch.get("coder_provider") or "").strip()
                migrated = {
                    "id": f"orch_{int(time.time() * 1000)}",
                    "name": "Orchestrator 1",
                    "planner_provider": p_prov,
                    "planner_model": p_mod,
                    "coder_provider": c_prov,
                    "coder_model": c_mod,
                    "max_handoffs": int(orch.get("max_handoffs", 0) or 0),
                }
                presets.append(migrated)
                self.save_config()
        return [dict(p) for p in presets if isinstance(p, dict)]

    def next_orchestrator_name(self) -> str:
        """Return the first unused numbered Orchestrator name (e.g. 'Orchestrator 1')."""
        presets = self.get_orchestrator_presets()
        used = {str(p.get("name") or "").strip().lower() for p in presets}
        n = 1
        while f"orchestrator {n}" in used:
            n += 1
        return f"Orchestrator {n}"

    def get_orchestrator_preset(self, preset_id: str) -> Optional[Dict[str, Any]]:
        """Find an Orchestrator preset by ID (or fallback by exact name)."""
        pid = str(preset_id or "").strip()
        if not pid:
            return None
        presets = self.get_orchestrator_presets()
        for p in presets:
            if str(p.get("id") or "") == pid:
                return p
        for p in presets:
            if str(p.get("name") or "") == pid:
                return p
        return None

    def save_orchestrator_preset(self, preset: Dict[str, Any]) -> Dict[str, Any]:
        """Insert or update an Orchestrator preset and persist config."""
        orch = self.config.setdefault("orchestrator", {})
        presets = orch.setdefault("presets", [])
        if not isinstance(presets, list):
            presets = []
            orch["presets"] = presets
        p_prov = str(preset.get("planner_provider") or "").strip()
        p_mod = str(preset.get("planner_model") or "").strip()
        c_prov = str(preset.get("coder_provider") or "").strip()
        c_mod = str(preset.get("coder_model") or "").strip()
        name = " ".join(str(preset.get("name") or "").strip().split())
        pid = str(preset.get("id") or "").strip() or f"orch_{int(time.time() * 1000)}"
        if not name:
            used = {str(p.get("name") or "").strip().lower() for p in presets if isinstance(p, dict) and str(p.get("id") or "") != pid}
            n = 1
            while f"orchestrator {n}" in used:
                n += 1
            name = f"Orchestrator {n}"
        entry = {
            "id": pid,
            "name": name or pid,
            "planner_provider": p_prov,
            "planner_model": p_mod,
            "coder_provider": c_prov,
            "coder_model": c_mod,
            "max_handoffs": int(preset.get("max_handoffs", orch.get("max_handoffs", 0)) or 0),
        }
        for idx, existing in enumerate(presets):
            if isinstance(existing, dict) and str(existing.get("id") or "") == pid:
                presets[idx] = entry
                break
        else:
            presets.append(entry)
        self.save_config()
        return entry

    def delete_orchestrator_preset(self, preset_id: str) -> bool:
        """Delete an Orchestrator preset by ID and persist config."""
        pid = str(preset_id or "").strip()
        orch = self.config.get("orchestrator") or {}
        presets = orch.get("presets") if isinstance(orch, dict) else None
        if not pid or not isinstance(presets, list):
            return False
        before = len(presets)
        orch["presets"] = [p for p in presets if not (isinstance(p, dict) and str(p.get("id") or "") == pid)]
        if len(orch["presets"]) != before:
            self.save_config()
            return True
        return False


_instance: Optional[SettingsManager] = None


def get_settings() -> SettingsManager:
    global _instance
    if _instance is None:
        _instance = SettingsManager()
    return _instance
