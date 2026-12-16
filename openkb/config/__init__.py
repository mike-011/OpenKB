"""OpenKB config package — split modules for focused responsibilities.

- `main.py`: config loading/layering, KB registry, global config
- `resolvers.py`: typed config value resolvers, LlmCredentialBundle
- `runtime.py`: process-wide LLM runtime state helpers
- `constants.py`: shared constants (DEFAULT_CONFIG, DEFAULT_ENTITY_TYPES)
- `paths.py`: shared filesystem paths (GLOBAL_CONFIG_DIR, etc.)
"""

from .constants import (
    DEFAULT_CONFIG,
    DEFAULT_ENTITY_TYPES,
)
from .main import (
    GLOBAL_CONFIG_DIR,
    GLOBAL_CONFIG_LOCK_PATH,
    GLOBAL_CONFIG_PATH,
    GLOBAL_SCALAR_KEYS,
    KB_NAME_RE,
    # Internal functions used by kb_admin.py — kept private but accessible
    # via the package so test monkeypatches on openkb.config.GLOBAL_CONFIG_PATH
    # are honored (config module is imported, not individual names).
    _atomic_yaml_dump,
    _is_kb_dir,
    _load_global_config_unlocked,
    _with_global_config_lock,
    kb_root_dir,
    load_config,
    load_global_config,
    register_kb,
    register_kb_alias,
    registered_kbs,
    resolve_effective_config,
    resolve_init_kb_dir,
    resolve_kb_alias,
    save_config,
    save_global_config,
    validate_kb_name,
)
from .resolvers import (
    LlmCredentialBundle,
    resolve_concurrency,
    resolve_credential_bundle,
    resolve_entity_types,
    resolve_extra_headers,
    resolve_litellm_settings,
    resolve_model_settings,
    resolve_parallel_tool_calls,
    resolve_per_request_overrides,
    resolve_timeout,
)
from .runtime import (
    get_extra_headers,
    get_parallel_tool_calls,
    get_timeout,
    get_timeout_extra_args,
    set_extra_headers,
    set_parallel_tool_calls,
    set_timeout,
)

__all__ = [
    # Constants
    "DEFAULT_CONFIG",
    "DEFAULT_ENTITY_TYPES",
    "GLOBAL_CONFIG_DIR",
    "GLOBAL_CONFIG_PATH",
    "GLOBAL_CONFIG_LOCK_PATH",
    "GLOBAL_SCALAR_KEYS",
    "KB_NAME_RE",
    # Load/save
    "load_config",
    "load_global_config",
    "register_kb",
    "register_kb_alias",
    "resolve_effective_config",
    "resolve_init_kb_dir",
    "resolve_kb_alias",
    "registered_kbs",
    "save_config",
    "save_global_config",
    "validate_kb_name",
    "kb_root_dir",
    # Resolvers
    "LlmCredentialBundle",
    "resolve_concurrency",
    "resolve_credential_bundle",
    "resolve_entity_types",
    "resolve_extra_headers",
    "resolve_litellm_settings",
    "resolve_model_settings",
    "resolve_parallel_tool_calls",
    "resolve_per_request_overrides",
    "resolve_timeout",
    # Runtime state
    "get_extra_headers",
    "get_parallel_tool_calls",
    "get_timeout",
    "get_timeout_extra_args",
    "set_extra_headers",
    "set_parallel_tool_calls",
    "set_timeout",
    # Internal (used by kb_admin.py)
    "_atomic_yaml_dump",
    "_is_kb_dir",
    "_load_global_config_unlocked",
    "_with_global_config_lock",
]
