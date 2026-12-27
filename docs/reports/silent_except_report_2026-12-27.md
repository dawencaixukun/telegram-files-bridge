# 静默异常审计报告（audit_silent_except）

- 扫描范围：生产代码（不含 tests/、scripts/）
- 判定规则：见 `scripts/audit_silent_except.py` 头部注释（AST 判定，不靠人眼）
- 复跑：`python scripts/audit_silent_except.py`（加 `--json` 输出机器可读摘要）

## 基线字段

```text
total_except: 820
swallowed: 368
intentional: 0
baseline_commit: 8dc1408
```

## 总览

| 指标 | 数量 |
|---|---:|
| except 处理器总数 | 820 |
| 已处理（有 log/raise/可观测返回） | 452 |
| **裸吞（待修）** | **368** |
| ├ 仅 pass/continue/return None（pure） | 210 |
| └ 赋值/兜底但无日志（fallback） | 158 |
| 显式豁免（`# intentional-silent: 原因`） | 0 |
| 裸吞中位于热点路径（函数名含 poll/watch/loop 等） | 21 |

## 裸吞按文件分布（Top 20）

| 文件 | 裸吞数 |
|---|---:|
| `services/thumb_frame_service.py` | 33 |
| `core/kurigram_backend.py` | 22 |
| `services/openlist_service.py` | 19 |
| `core/backend.py` | 17 |
| `core/state.py` | 17 |
| `routers/system.py` | 17 |
| `services/archive_service.py` | 17 |
| `services/browse_service.py` | 17 |
| `services/task_service.py` | 17 |
| `services/bt_service.py` | 14 |
| `routers/browse.py` | 13 |
| `services/m3u8_service.py` | 13 |
| `routers/ext_m3u8.py` | 12 |
| `bridge_server.py` | 10 |
| `routers/library.py` | 9 |
| `services/doctor_service.py` | 9 |
| `core/config.py` | 8 |
| `core/logging.py` | 8 |
| `services/local_thumb_service.py` | 8 |
| `routers/api.py` | 7 |

## 裸吞按异常类型分布

| 异常类型 | 裸吞数 |
|---|---:|
| `Exception` | 167 |
| `(TypeError, ValueError)` | 67 |
| `OSError` | 51 |
| `FileNotFoundError` | 16 |
| `asyncio.CancelledError` | 14 |
| `(ValueError, TypeError)` | 13 |
| `ValueError` | 8 |
| `(RqbitError, TypeError, ValueError)` | 4 |
| `asyncio.TimeoutError` | 4 |
| `(TypeError, ValueError, ZeroDivisionError)` | 3 |
| `BaseException` | 3 |
| `_OpenListAuthErr` | 3 |
| `(OSError, ValueError)` | 2 |
| `(asyncio.TimeoutError, Exception)` | 2 |
| `RuntimeError` | 2 |
| `TypeError` | 2 |
| `(IndexError, ValueError)` | 1 |
| `(OSError, KeyError)` | 1 |
| `(TypeError, ValueError, OSError)` | 1 |
| `RqbitError` | 1 |
| `asyncio.QueueEmpty` | 1 |
| `asyncio.QueueFull` | 1 |
| `json.JSONDecodeError` | 1 |

## 裸吞明细（P0b 待补日志）

### `bridge_server.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 251 | `_shutdown` | `asyncio.CancelledError` | bare-pure |  |
| 257 | `_shutdown` | `asyncio.CancelledError` | bare-pure |  |
| 263 | `_shutdown` | `asyncio.CancelledError` | bare-pure |  |
| 269 | `_shutdown` | `asyncio.CancelledError` | bare-pure |  |
| 275 | `_shutdown` | `asyncio.CancelledError` | bare-pure |  |
| 285 | `_shutdown` | `Exception` | bare-pure |  |
| 290 | `_shutdown` | `Exception` | bare-pure |  |
| 295 | `_shutdown` | `Exception` | bare-pure |  |
| 304 | `_shutdown` | `Exception` | bare-pure |  |
| 364 | `__setattr__` | `Exception` | bare-pure |  |

### `core/auth.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 118 | `_init_gate_open` | `Exception` | bare-fallback |  |
| 138 | `_ip_in_networks` | `ValueError` | bare-pure |  |

### `core/backend.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 132 | `ping` | `Exception` | bare-fallback |  |
| 459 | `list_files_all_pages` | `(TypeError, ValueError)` | bare-pure |  |
| 677 | `_persisted_backend_choice` | `Exception` | bare-pure |  |
| 693 | `_read_backend_credentials` | `FileNotFoundError` | bare-pure |  |
| 765 | `backend_status` | `Exception` | bare-fallback |  |
| 815 | `switch_to` | `Exception` | bare-fallback |  |
| 828 | `switch_to` | `Exception` | bare-fallback |  |
| 875 | `switch_to` | `Exception` | bare-fallback |  |
| 943 | `_load_backend_credentials` | `FileNotFoundError` | bare-pure |  |
| 985 | `_task_event_from_ws` | `(TypeError, ValueError, ZeroDivisionError)` | bare-fallback |  |
| 1046 | `_ws_consume` | `json.JSONDecodeError` | bare-fallback |  |
| 1140 | `_tg_ensure_client` | `Exception` | bare-pure |  |
| 1167 | `_tg_wizard_close` | `Exception` | bare-pure |  |
| 1194 | `_tg_state_of` | `(TypeError, ValueError)` | bare-pure |  |
| 1212 | `_tg_state_of` | `(TypeError, ValueError)` | bare-pure |  |
| 1229 | `_tg_code_length` | `Exception` | bare-pure |  |
| 1245 | `_tg_code_length` | `(TypeError, ValueError)` | bare-pure |  |

### `core/browse_pins.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 86 | `_browse_pins_load` | `FileNotFoundError` | bare-pure |  |

### `core/config.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 545 | `_keyword_dir_match` | `Exception` | bare-fallback |  |
| 858 | `_sum_human` | `(ValueError, TypeError)` | bare-pure |  |
| 949 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | bare-pure |  |
| 957 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | bare-pure |  |
| 964 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | bare-pure |  |
| 973 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | bare-pure |  |
| 980 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | bare-pure |  |
| 1013 | `_tg_err` | `Exception` | bare-pure |  |

### `core/cooldown.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 112 | `_load` | `FileNotFoundError` | bare-pure |  |

### `core/kurigram_backend.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 143 | `__init__` | `OSError` | bare-pure |  |
| 151 | `close` | `Exception` | bare-pure |  |
| 272 | `find_file` | `(TypeError, ValueError)` | bare-fallback |  |
| 281 | `find_file` | `(TypeError, ValueError)` | bare-fallback |  |
| 554 | `file_row_to_rec` | `Exception` | bare-fallback |  |
| 647 | `__init__` | `OSError` | bare-pure |  |
| 739 | `_seed_admin_from_saved_credentials` | `Exception` | bare-fallback |  |
| 904 | `_session_names` | `OSError` | bare-pure |  |
| 913 | `_chmod_sessions` | `OSError` | bare-pure |  |
| 915 | `_chmod_sessions` | `OSError` | bare-pure |  |
| 983 | `close` | `Exception` | bare-pure |  |
| 1023 | `_client_for` | `(TypeError, ValueError)` | bare-fallback |  |
| 1041 | `_register_handlers` | `Exception` | bare-pure |  |
| 1135 | `on_chat_visibility_changed` | `(TypeError, ValueError)` | bare-pure |  |
| 1503 | `_publish_task` | `Exception` | bare-pure |  |
| 1541 | `_hash_and_mark` | `Exception` | bare-fallback |  |
| 1710 | `_run_download` | `OSError` | bare-pure |  |
| 1762 | `start_download_multiple` | `Exception` | bare-fallback |  |
| 1911 | `fetch_file_bytes` | `OSError` | bare-pure |  |
| 1955 | `_fetch_thumb_remote` | `OSError` | bare-pure |  |
| 2155 | `wizard_reset` | `Exception` | bare-pure |  |
| 2212 | `_wizard_finish` | `Exception` | bare-pure |  |

### `core/logging.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 48 | `__init__` | `OSError` | bare-pure |  |
| 64 | `_load` | `ValueError` | bare-pure |  |
| 76 | `_load` | `Exception` | bare-pure |  |
| 87 | `_persist` | `OSError` | bare-pure |  |
| 91 | `_persist` | `Exception` | bare-pure |  |
| 136 | `emit` | `Exception` | bare-pure |  |
| 173 | `publish` | `asyncio.QueueFull` | bare-fallback |  |
| 177 | `publish` | `Exception` | bare-pure |  |

### `core/paths.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 109 | `_ensure_dirs` | `OSError` | bare-pure |  |
| 131 | `_move_with_symlink` | `OSError` | bare-fallback |  |
| 172 | `_rewrite_download_paths` | `OSError` | bare-pure |  |
| 187 | `_rewrite_download_paths` | `Exception` | bare-fallback |  |
| 202 | `_clean_dead` | `OSError` | bare-pure |  |
| 230 | `migrate` | `OSError` | bare-pure |  |

### `core/rqbit_client.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 65 | `rqbit_auth` | `OSError` | bare-pure |  |

### `core/signed_url.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 39 | `_load_secret` | `Exception` | bare-pure |  |

### `core/state.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 233 | `_trigger_flood_wait` | `(ValueError, TypeError)` | bare-fallback |  |
| 452 | `_throttle_config_load` | `(TypeError, ValueError)` | bare-pure |  |
| 458 | `_throttle_config_load` | `(TypeError, ValueError)` | bare-pure |  |
| 465 | `_throttle_config_load` | `(TypeError, ValueError)` | bare-pure |  |
| 576 | `_flood_wait_timer_loop` | `asyncio.CancelledError` | bare-pure | hot |
| 598 | `_ensure_flood_wait_timer` | `RuntimeError` | bare-pure |  |
| 691 | `_archive_load` | `FileNotFoundError` | bare-pure |  |
| 788 | `_archive_config_load` | `FileNotFoundError` | bare-pure |  |
| 840 | `_subs_load` | `FileNotFoundError` | bare-pure |  |
| 875 | `_watch_seen_load` | `FileNotFoundError` | bare-pure | hot |
| 893 | `_notify_config_load` | `Exception` | bare-pure |  |
| 920 | `_notify_config_save` | `Exception` | bare-pure |  |
| 955 | `_openlist_update_base_url` | `Exception` | bare-fallback |  |
| 985 | `_openlist_load` | `FileNotFoundError` | bare-pure |  |
| 1008 | `_openlist_clear` | `FileNotFoundError` | bare-pure |  |
| 1259 | `_custom_notes_load` | `FileNotFoundError` | bare-pure |  |
| 1287 | `_downloaded_registry_load` | `FileNotFoundError` | bare-pure |  |

### `core/task_registry.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 57 | `exception` | `BaseException` | bare-pure |  |
| 97 | `_finalize` | `BaseException` | bare-pure |  |

### `core/templates.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 100 | `_stages` | `(TypeError, ValueError)` | bare-fallback |  |
| 107 | `_pct` | `(TypeError, ValueError, ZeroDivisionError)` | bare-pure |  |

### `routers/api.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 181 | `api_files_check_dedup` | `Exception` | bare-fallback |  |
| 211 | `api_files_check_dedup` | `Exception` | bare-pure |  |
| 417 | `api_tg_quick_download` | `(TypeError, ValueError)` | bare-pure |  |
| 485 | `api_tg_quick_download` | `Exception` | bare-fallback |  |
| 633 | `_preview_thumb_response` | `Exception` | bare-fallback |  |
| 662 | `preview_file` | `Exception` | bare-pure |  |
| 691 | `preview_file` | `Exception` | bare-pure |  |

### `routers/archive.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 171 | `archive_cancel` | `Exception` | bare-fallback |  |
| 200 | `api_archive_failed_summary` | `Exception` | bare-pure |  |
| 268 | `api_archive_retry_failed` | `Exception` | bare-fallback | hot |
| 397 | `api_archive_failed_dismiss` | `Exception` | bare-fallback |  |
| 487 | `archive_config_post` | `(TypeError, ValueError)` | bare-pure |  |
| 494 | `archive_config_post` | `(TypeError, ValueError)` | bare-pure |  |
| 499 | `archive_config_post` | `(TypeError, ValueError)` | bare-pure |  |

### `routers/auth.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 47 | `login_submit` | `Exception` | bare-pure |  |
| 144 | `auth_password` | `Exception` | bare-pure |  |

### `routers/browse.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 140 | `browse_set_pins` | `Exception` | bare-fallback |  |
| 166 | `browse_set_pins_bulk` | `Exception` | bare-fallback |  |
| 192 | `browse_clear_pins` | `Exception` | bare-fallback |  |
| 239 | `browse_watch_rules_set` | `Exception` | bare-fallback | hot |
| 313 | `partial_browse_files` | `ValueError` | bare-fallback |  |
| 346 | `browse_link_download` | `Exception` | bare-fallback |  |
| 398 | `_link_dup_of` | `Exception` | bare-fallback |  |
| 405 | `_link_dup_of` | `Exception` | bare-fallback |  |
| 423 | `browse_link_resolve` | `Exception` | bare-fallback |  |
| 512 | `browse_link_thumbs` | `Exception` | bare-fallback |  |
| 544 | `browse_download` | `Exception` | bare-fallback |  |
| 568 | `browse_download` | `Exception` | bare-fallback |  |
| 581 | `browse_download` | `(TypeError, ValueError)` | bare-pure |  |

### `routers/ext_m3u8.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 69 | `ext_m3u8_resolve` | `Exception` | bare-fallback |  |
| 92 | `ext_m3u8_submit` | `Exception` | bare-fallback |  |
| 147 | `ext_m3u8_tasks` | `(ValueError, TypeError)` | bare-fallback |  |
| 164 | `ext_m3u8_cancel` | `Exception` | bare-fallback |  |
| 189 | `ext_m3u8_retry` | `Exception` | bare-fallback | hot |
| 230 | `ext_m3u8_delete` | `Exception` | bare-fallback |  |
| 264 | `portal_m3u8_tasks` | `(TypeError, ValueError)` | bare-fallback |  |
| 283 | `portal_m3u8_submit` | `Exception` | bare-fallback |  |
| 327 | `portal_m3u8_submit` | `Exception` | bare-fallback |  |
| 359 | `portal_m3u8_cancel` | `Exception` | bare-fallback |  |
| 374 | `portal_m3u8_retry` | `Exception` | bare-fallback | hot |
| 389 | `portal_m3u8_delete` | `Exception` | bare-fallback |  |

### `routers/library.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 207 | `_attach_cloud_frame_thumb` | `Exception` | bare-pure |  |
| 256 | `library_cloud_frame_batch` | `Exception` | bare-fallback |  |
| 391 | `library_cloud_cover_candidates` | `Exception` | bare-fallback |  |
| 402 | `library_cloud_cover_candidates` | `(TypeError, ValueError)` | bare-fallback |  |
| 434 | `library_cloud_cover_select` | `Exception` | bare-fallback |  |
| 515 | `partial_cloud_cards` | `(TypeError, ValueError)` | bare-fallback |  |
| 519 | `partial_cloud_cards` | `(TypeError, ValueError)` | bare-fallback |  |
| 1117 | `library_cloud_retrieve_cancel` | `Exception` | bare-fallback |  |
| 1296 | `api_cloud_move` | `Exception` | bare-pure |  |

### `routers/media.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 49 | `_uid_remote_path` | `Exception` | bare-pure |  |
| 64 | `_uid_local_path` | `Exception` | bare-pure |  |
| 67 | `_uid_local_path` | `Exception` | bare-pure |  |
| 85 | `signed_media` | `Exception` | bare-fallback |  |
| 119 | `signed_media` | `Exception` | bare-pure |  |

### `routers/rename.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 44 | `rename_models` | `Exception` | bare-pure |  |
| 56 | `rename_scan` | `Exception` | bare-pure |  |
| 87 | `rename_dirs` | `Exception` | bare-pure |  |

### `routers/subscriptions.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 47 | `api_subscriptions_add` | `(ValueError, TypeError)` | bare-fallback |  |
| 100 | `api_subscriptions_update` | `(ValueError, TypeError)` | bare-pure |  |
| 130 | `api_subscriptions_reorder` | `(TypeError, ValueError)` | bare-fallback |  |

### `routers/system.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 46 | `gen` | `ValueError` | bare-fallback |  |
| 53 | `gen` | `asyncio.TimeoutError` | bare-fallback |  |
| 55 | `gen` | `asyncio.CancelledError` | bare-pure |  |
| 76 | `gen` | `Exception` | bare-pure |  |
| 82 | `gen` | `asyncio.TimeoutError` | bare-fallback |  |
| 84 | `gen` | `asyncio.CancelledError` | bare-pure |  |
| 170 | `tg_login_step1` | `Exception` | bare-fallback |  |
| 221 | `tg_login_step2` | `Exception` | bare-fallback |  |
| 260 | `tg_login_step3` | `Exception` | bare-fallback |  |
| 393 | `openlist_logout` | `Exception` | bare-pure |  |
| 446 | `backend_switch` | `Exception` | bare-fallback |  |
| 457 | `backend_switch` | `Exception` | bare-pure |  |
| 467 | `backend_kurigram_credentials` | `Exception` | bare-fallback |  |
| 493 | `backend_kurigram_backfill` | `Exception` | bare-fallback |  |
| 686 | `api_notify_save_config` | `Exception` | bare-fallback |  |
| 705 | `api_notify_save_config` | `(ValueError, TypeError)` | bare-pure |  |
| 733 | `api_notify_test_send` | `Exception` | bare-fallback |  |

### `routers/tasks.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 43 | `_filter_tasks` | `ValueError` | bare-pure |  |
| 52 | `_page_slice` | `(TypeError, ValueError)` | bare-fallback |  |
| 56 | `_page_slice` | `(TypeError, ValueError)` | bare-fallback |  |
| 406 | `upload_saved` | `Exception` | bare-fallback |  |

### `services/archive_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 254 | `_archive_worker` | `_OpenListAuthErr` | bare-fallback |  |
| 388 | `_archive_worker` | `Exception` | bare-pure |  |
| 393 | `_archive_worker` | `Exception` | bare-pure |  |
| 468 | `_ol_thumb_of_uid` | `Exception` | bare-pure |  |
| 475 | `_ol_thumb_of_uid` | `Exception` | bare-pure |  |
| 643 | `_raw_files_map` | `Exception` | bare-fallback |  |
| 731 | `_heal_cloud_rows` | `Exception` | bare-fallback |  |
| 803 | `_cloud_scan_roots` | `Exception` | bare-fallback |  |
| 1078 | `_cloud_archive_rows` | `Exception` | bare-fallback |  |
| 1083 | `_cloud_archive_rows` | `Exception` | bare-pure |  |
| 1355 | `_check_file_dedup` | `Exception` | bare-fallback |  |
| 1994 | `_archive_heal_false_failures` | `_OpenListAuthErr` | bare-pure |  |
| 2057 | `_account_local_index` | `Exception` | bare-fallback |  |
| 2063 | `_account_local_index` | `Exception` | bare-pure |  |
| 2071 | `_account_local_index` | `Exception` | bare-pure |  |
| 2194 | `_archive_reconcile_local_cleanup` | `_OpenListAuthErr` | bare-pure |  |
| 2261 | `_auto_archive_loop` | `asyncio.CancelledError` | bare-pure | hot |

### `services/backup_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 41 | `_deploy_backup_files` | `OSError` | bare-pure |  |

### `services/browse_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 226 | `_link_row_of` | `(TypeError, ValueError, OSError)` | bare-fallback |  |
| 301 | `_browse_links` | `(TypeError, ValueError)` | bare-fallback |  |
| 335 | `_browse_links` | `(TypeError, ValueError)` | bare-fallback |  |
| 424 | `_link_index_load` | `FileNotFoundError` | bare-pure |  |
| 526 | `_link_archive_state` | `Exception` | bare-fallback |  |
| 537 | `_link_archive_state` | `Exception` | bare-pure |  |
| 558 | `_link_archive_state` | `Exception` | bare-fallback |  |
| 565 | `_link_archive_state` | `(TypeError, ValueError)` | bare-fallback |  |
| 585 | `_link_rec_candidate` | `(TypeError, ValueError)` | bare-pure |  |
| 590 | `_link_rec_candidate` | `(TypeError, ValueError)` | bare-fallback |  |
| 719 | `_resolve_link_thumbs` | `(TypeError, ValueError)` | bare-fallback |  |
| 767 | `_resolve_link_thumbs` | `Exception` | bare-fallback |  |
| 926 | `_browse_rows` | `(TypeError, ValueError)` | bare-fallback |  |
| 1037 | `_browse_files` | `(TypeError, ValueError)` | bare-fallback |  |
| 1073 | `prewarm_browse_cache` | `asyncio.CancelledError` | bare-pure |  |
| 1075 | `prewarm_browse_cache` | `Exception` | bare-pure |  |
| 1079 | `prewarm_browse_cache` | `asyncio.CancelledError` | bare-pure |  |

### `services/bt_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 182 | `bt_config_load` | `(OSError, ValueError)` | bare-fallback |  |
| 215 | `_bt_tasks_load` | `(OSError, ValueError)` | bare-pure |  |
| 240 | `get_bt_tasks` | `(TypeError, ValueError)` | bare-fallback |  |
| 360 | `submit_bt` | `(TypeError, ValueError)` | bare-fallback |  |
| 368 | `submit_bt` | `(RqbitError, TypeError, ValueError)` | bare-pure |  |
| 385 | `cancel_bt_task` | `(RqbitError, TypeError, ValueError)` | bare-pure |  |
| 421 | `_bt_prune_empty_dirs` | `OSError` | bare-pure |  |
| 584 | `_bt_expire_task` | `(RqbitError, TypeError, ValueError)` | bare-pure |  |
| 614 | `bt_sweep_once` | `(TypeError, ValueError)` | bare-pure | hot |
| 638 | `bt_sweep_once` | `(RqbitError, TypeError, ValueError)` | bare-pure | hot |
| 658 | `bt_sweep_once` | `RqbitError` | bare-pure | hot |
| 680 | `bt_sweep_once` | `(TypeError, ValueError)` | bare-fallback | hot |
| 695 | `bt_sweep_once` | `Exception` | bare-fallback | hot |
| 708 | `bt_sweep_once` | `Exception` | bare-pure | hot |

### `services/derivative_queue.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 60 | `_env_int` | `(TypeError, ValueError)` | bare-fallback |  |
| 68 | `_env_float` | `(TypeError, ValueError)` | bare-fallback |  |
| 110 | `load` | `FileNotFoundError` | bare-pure |  |
| 381 | `worker_loop` | `BaseException` | bare-pure | hot |
| 387 | `worker_loop` | `asyncio.TimeoutError` | bare-fallback | hot |
| 389 | `worker_loop` | `asyncio.CancelledError` | bare-pure | hot |
| 484 | `bootstrap_from_archive_jobs` | `Exception` | bare-fallback |  |

### `services/disk_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 139 | `_disk_scan_subtree` | `OSError` | bare-fallback |  |
| 146 | `_disk_scan_subtree` | `OSError` | bare-fallback |  |

### `services/doctor_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 115 | `_doctor_probe_tdlib` | `Exception` | bare-pure |  |
| 184 | `_doctor_probe_openlist` | `(asyncio.TimeoutError, Exception)` | bare-fallback |  |
| 195 | `_doctor_probe_openlist` | `(asyncio.TimeoutError, Exception)` | bare-fallback |  |
| 252 | `_doctor_probe_local_storage` | `Exception` | bare-fallback |  |
| 326 | `_doctor_probe_bt_engine` | `asyncio.TimeoutError` | bare-fallback |  |
| 328 | `_doctor_probe_bt_engine` | `Exception` | bare-fallback |  |
| 336 | `_doctor_probe_bt_engine` | `Exception` | bare-fallback |  |
| 341 | `_doctor_probe_bt_engine` | `Exception` | bare-fallback |  |
| 347 | `_doctor_probe_bt_engine` | `Exception` | bare-fallback |  |

### `services/local_thumb_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 59 | `_local_thumb_cache_path` | `OSError` | bare-fallback |  |
| 69 | `_local_thumb_prune` | `OSError` | bare-pure |  |
| 78 | `_local_thumb_prune` | `OSError` | bare-pure |  |
| 84 | `_local_thumb_prune` | `OSError` | bare-pure |  |
| 118 | `_local_thumb_file` | `OSError` | bare-pure |  |
| 135 | `_local_thumb_file` | `OSError` | bare-pure |  |
| 150 | `_local_thumb_file` | `OSError` | bare-pure |  |
| 159 | `_local_thumb_file` | `OSError` | bare-pure |  |

### `services/m3u8_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 98 | `get_or_create_ext_token` | `Exception` | bare-pure |  |
| 241 | `parse_m3u8_content` | `Exception` | bare-fallback |  |
| 367 | `_clean_old_m3u8_tasks` | `Exception` | bare-pure |  |
| 508 | `_download_worker` | `Exception` | bare-pure |  |
| 521 | `_download_worker` | `Exception` | bare-fallback |  |
| 758 | `_download_worker` | `asyncio.CancelledError` | bare-fallback |  |
| 765 | `_download_worker` | `Exception` | bare-fallback |  |
| 941 | `cancel_m3u8_task` | `Exception` | bare-pure |  |
| 1001 | `reset_ext_token` | `OSError` | bare-pure |  |
| 1059 | `_safe_remove_task_dir` | `OSError` | bare-pure |  |
| 1105 | `sweep_m3u8_tmp_dirs` | `OSError` | bare-pure | hot |
| 1123 | `sweep_m3u8_tmp_dirs` | `(TypeError, ValueError)` | bare-fallback | hot |
| 1131 | `sweep_m3u8_tmp_dirs` | `OSError` | bare-fallback | hot |

### `services/media_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 87 | `_thumb_heal_local_bytes` | `OSError` | bare-fallback |  |

### `services/notification_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 35 | `_spawn_notification` | `TypeError` | bare-fallback |  |
| 77 | `_send_via_bot` | `Exception` | bare-pure |  |
| 133 | `_dispatch_notification` | `TypeError` | bare-fallback |  |

### `services/openlist_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 56 | `_openlist_api_login` | `(TypeError, ValueError)` | bare-fallback |  |
| 137 | `_openlist_relogin_load_once` | `FileNotFoundError` | bare-pure |  |
| 146 | `_openlist_relogin_load_once` | `(TypeError, ValueError)` | bare-pure |  |
| 174 | `_openlist_relogin_reset` | `Exception` | bare-pure |  |
| 345 | `_openlist_env` | `(TypeError, ValueError)` | bare-fallback |  |
| 401 | `_openlist_relocate_after_rename` | `(TypeError, ValueError)` | bare-pure |  |
| 481 | `_openlist_stat_ex` | `Exception` | bare-fallback |  |
| 488 | `_openlist_stat_ex` | `(TypeError, ValueError)` | bare-fallback |  |
| 605 | `_openlist_list_all` | `(TypeError, ValueError)` | bare-fallback |  |
| 730 | `_openlist_tree_build` | `(TypeError, ValueError)` | bare-fallback |  |
| 762 | `_openlist_tree_locate` | `(TypeError, ValueError)` | bare-fallback |  |
| 903 | `gen` | `Exception` | bare-pure |  |
| 1152 | `_is_internal_thumb_host` | `(IndexError, ValueError)` | bare-pure |  |
| 1166 | `_openlist_thumb_allowed_hosts` | `ValueError` | bare-fallback |  |
| 1231 | `openlist_fetch_thumb` | `ValueError` | bare-pure |  |
| 1401 | `_openlist_mtime_epoch` | `Exception` | bare-pure |  |
| 1407 | `_openlist_mtime_epoch` | `ValueError` | bare-pure |  |
| 1789 | `openlist_download_to_file` | `OSError` | bare-pure |  |
| 1795 | `openlist_download_to_file` | `OSError` | bare-pure |  |

### `services/rename_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 349 | `archive_default_root` | `Exception` | bare-pure |  |
| 507 | `scan_local` | `OSError` | bare-pure |  |
| 590 | `extract_montage` | `Exception` | bare-pure |  |
| 647 | `fetch_models` | `Exception` | bare-fallback |  |
| 728 | `_process_one` | `Exception` | bare-fallback |  |

### `services/retrieve_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 132 | `_retrieve_worker` | `OSError` | bare-fallback |  |
| 192 | `_retrieve_worker` | `asyncio.CancelledError` | bare-fallback |  |
| 201 | `_retrieve_worker` | `Exception` | bare-pure |  |
| 212 | `_retrieve_worker` | `OSError` | bare-fallback |  |
| 252 | `_retrieve_parts_cleanup` | `OSError` | bare-pure |  |

### `services/storage_provider.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 65 | `load` | `FileNotFoundError` | bare-pure |  |
| 177 | `thumb_url` | `Exception` | bare-fallback |  |

### `services/subscription_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 60 | `_render_dir_template` | `(ValueError, TypeError)` | bare-fallback |  |
| 81 | `_render_dir_template` | `(ValueError, TypeError)` | bare-fallback |  |
| 234 | `_subs_json_body` | `Exception` | bare-pure |  |

### `services/task_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 82 | `_task_sort_key` | `(TypeError, ValueError)` | bare-fallback |  |
| 168 | `_downloads_dir_scan` | `OSError` | bare-pure |  |
| 353 | `_to_task` | `(TypeError, ValueError, ZeroDivisionError)` | bare-fallback |  |
| 362 | `_to_task` | `(TypeError, ValueError)` | bare-fallback |  |
| 369 | `_to_task` | `(TypeError, ValueError)` | bare-fallback |  |
| 381 | `_to_task` | `(TypeError, ValueError)` | bare-fallback |  |
| 399 | `_to_task` | `(TypeError, ValueError)` | bare-pure |  |
| 554 | `_is_real_task` | `(TypeError, ValueError)` | bare-pure |  |
| 574 | `_build_tasks` | `(TypeError, ValueError)` | bare-pure |  |
| 925 | `_tg_account_state` | `(TypeError, ValueError)` | bare-fallback |  |
| 1055 | `_record_disk_sample` | `Exception` | bare-fallback |  |
| 1142 | `_dashboard_stats` | `(TypeError, ValueError)` | bare-pure |  |
| 1252 | `_dashboard_stats` | `(TypeError, ValueError)` | bare-pure |  |
| 1288 | `_dashboard_stats` | `(TypeError, ValueError)` | bare-pure |  |
| 1722 | `_resolve_links_to_files` | `Exception` | bare-pure |  |
| 1737 | `_resolve_links_to_files` | `(TypeError, ValueError)` | bare-pure |  |
| 1746 | `_resolve_links_to_files` | `Exception` | bare-fallback |  |

### `services/throttle_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 293 | `throttle_save_config` | `(TypeError, ValueError)` | bare-pure |  |
| 541 | `_release_batch` | `Exception` | bare-pure |  |
| 656 | `_ensure_loop` | `RuntimeError` | bare-pure | hot |

### `services/thumb_common.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 63 | `grab_frame` | `Exception` | bare-pure |  |

### `services/thumb_frame_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 85 | `image_stats` | `Exception` | bare-fallback |  |
| 108 | `_stats_via_ffmpeg` | `Exception` | bare-pure |  |
| 145 | `_load_verdicts` | `Exception` | bare-pure |  |
| 152 | `_save_verdicts` | `Exception` | bare-pure |  |
| 176 | `seek_points` | `(TypeError, ValueError)` | bare-fallback |  |
| 203 | `extract_best_frame` | `OSError` | bare-pure |  |
| 222 | `extract_best_frame` | `Exception` | bare-pure |  |
| 227 | `extract_best_frame` | `OSError` | bare-pure |  |
| 235 | `_prune_cache` | `OSError` | bare-pure |  |
| 243 | `_prune_cache` | `OSError` | bare-pure |  |
| 253 | `_prune_cache` | `OSError` | bare-pure |  |
| 268 | `_store_cache` | `OSError` | bare-pure |  |
| 279 | `cached_frame` | `OSError` | bare-pure |  |
| 326 | `_lookup_source` | `Exception` | bare-pure |  |
| 344 | `_lookup_source` | `Exception` | bare-pure |  |
| 368 | `_cloud_direct_url` | `Exception` | bare-pure |  |
| 427 | `frame_replacement` | `Exception` | bare-pure |  |
| 489 | `_run_cloud_frame` | `Exception` | bare-fallback |  |
| 582 | `_worker` | `asyncio.QueueEmpty` | bare-pure |  |
| 594 | `_worker` | `Exception` | bare-fallback |  |
| 672 | `candidate_seek_points` | `(TypeError, ValueError)` | bare-fallback |  |
| 676 | `candidate_seek_points` | `(TypeError, ValueError)` | bare-fallback |  |
| 745 | `_one` | `Exception` | bare-pure |  |
| 750 | `_one` | `OSError` | bare-pure |  |
| 809 | `_prune_cover_jobs` | `OSError` | bare-pure |  |
| 842 | `cover_job_status` | `(TypeError, ValueError)` | bare-fallback |  |
| 884 | `_download_temp` | `OSError` | bare-pure |  |
| 934 | `_run_cover_job` | `Exception` | bare-fallback |  |
| 943 | `_run_cover_job` | `OSError` | bare-pure |  |
| 954 | `cover_cleanup_loop` | `Exception` | bare-pure | hot |
| 994 | `cover_candidate_frame` | `(TypeError, ValueError)` | bare-pure |  |
| 1001 | `cover_candidate_frame` | `(OSError, KeyError)` | bare-pure |  |
| 1051 | `cloud_card_meta` | `Exception` | bare-fallback |  |

### `services/watch_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 89 | `_tg_authorized` | `(TypeError, ValueError)` | bare-pure |  |
| 144 | `_enqueue_new` | `(TypeError, ValueError)` | bare-pure |  |
| 180 | `_enqueue_new` | `Exception` | bare-pure |  |
| 702 | `_auto_rename_archived_job` | `Exception` | bare-pure |  |
| 738 | `_auto_rename_archived_job` | `Exception` | bare-pure |  |
| 779 | `sync_chat_custom_notes` | `Exception` | bare-pure |  |

### `services/watermark_service.py`

| 行 | 函数 | 异常类型 | 子类 | 热点 |
|---:|---|---|---|---|
| 353 | `_enqueue_waiting_disk_links` | `Exception` | bare-fallback |  |
| 361 | `_enqueue_waiting_disk_links` | `Exception` | bare-fallback |  |

## 显式豁免明细

（无）

