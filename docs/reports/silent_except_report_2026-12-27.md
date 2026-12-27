# 静默异常审计报告（audit_silent_except）

- 扫描范围：生产代码（不含 tests/、scripts/）
- 判定规则：见 `scripts/audit_silent_except.py` 头部注释（AST 判定，不靠人眼）
- 复跑：`python scripts/audit_silent_except.py`（加 `--json` 输出机器可读摘要）

## 基线字段

```text
total_except: 821
swallowed: 367
bare_wide: 170
bare_narrow: 197
intentional: 0
baseline_commit: 50aca49
```

## 总览

| 指标 | 数量 |
|---|---:|
| except 处理器总数 | 821 |
| 已处理（有 log/raise/可观测返回） | 454 |
| **裸吞（待修）** | **367** |
| ├ Tier A · wide（`Exception`/`BaseException`/裸 `except`）→ `--max-bare` 只计这档 | 170 |
| └ Tier B · narrow（具体异常类型）→ 只进报告 | 197 |
| ├ 仅 pass/continue/return None（pure） | 208 |
| └ 赋值/兜底但无日志（fallback） | 159 |
| 显式豁免（`# intentional-silent: 原因`） | 0 |
| 裸吞中位于热点路径（函数名含 poll/watch/loop 等） | 21 |

## 裸吞按文件分布（Top 20，分档）

| 文件 | 裸吞总数 | Tier A · wide | Tier B · narrow |
|---|---:|---:|---:|
| `services/thumb_frame_service.py` | 33 | 15 | 18 |
| `core/kurigram_backend.py` | 20 | 8 | 12 |
| `services/openlist_service.py` | 19 | 4 | 15 |
| `core/backend.py` | 17 | 9 | 8 |
| `core/state.py` | 17 | 3 | 14 |
| `routers/system.py` | 17 | 11 | 6 |
| `services/archive_service.py` | 17 | 13 | 4 |
| `services/browse_service.py` | 17 | 5 | 12 |
| `services/task_service.py` | 17 | 3 | 14 |
| `services/bt_service.py` | 14 | 2 | 12 |
| `routers/browse.py` | 13 | 11 | 2 |
| `services/m3u8_service.py` | 13 | 7 | 6 |
| `routers/ext_m3u8.py` | 12 | 10 | 2 |
| `bridge_server.py` | 10 | 5 | 5 |
| `routers/library.py` | 9 | 6 | 3 |
| `services/doctor_service.py` | 9 | 8 | 1 |
| `core/config.py` | 8 | 2 | 6 |
| `core/logging.py` | 8 | 4 | 4 |
| `services/local_thumb_service.py` | 8 | 0 | 8 |
| `core/paths.py` | 7 | 1 | 6 |

## 裸吞按异常类型分布

| 异常类型 | 裸吞数 |
|---|---:|
| `Exception` | 165 |
| `(TypeError, ValueError)` | 67 |
| `OSError` | 52 |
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

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 269 | `_shutdown` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 275 | `_shutdown` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 281 | `_shutdown` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 287 | `_shutdown` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 293 | `_shutdown` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 303 | `_shutdown` | `Exception` | wide | bare-pure |  |
| 308 | `_shutdown` | `Exception` | wide | bare-pure |  |
| 313 | `_shutdown` | `Exception` | wide | bare-pure |  |
| 322 | `_shutdown` | `Exception` | wide | bare-pure |  |
| 382 | `__setattr__` | `Exception` | wide | bare-pure |  |

### `core/auth.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 118 | `_init_gate_open` | `Exception` | wide | bare-fallback |  |
| 138 | `_ip_in_networks` | `ValueError` | narrow | bare-pure |  |

### `core/backend.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 132 | `ping` | `Exception` | wide | bare-fallback |  |
| 459 | `list_files_all_pages` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 677 | `_persisted_backend_choice` | `Exception` | wide | bare-pure |  |
| 693 | `_read_backend_credentials` | `FileNotFoundError` | narrow | bare-pure |  |
| 765 | `backend_status` | `Exception` | wide | bare-fallback |  |
| 815 | `switch_to` | `Exception` | wide | bare-fallback |  |
| 828 | `switch_to` | `Exception` | wide | bare-fallback |  |
| 875 | `switch_to` | `Exception` | wide | bare-fallback |  |
| 943 | `_load_backend_credentials` | `FileNotFoundError` | narrow | bare-pure |  |
| 985 | `_task_event_from_ws` | `(TypeError, ValueError, ZeroDivisionError)` | narrow | bare-fallback |  |
| 1046 | `_ws_consume` | `json.JSONDecodeError` | narrow | bare-fallback |  |
| 1140 | `_tg_ensure_client` | `Exception` | wide | bare-pure |  |
| 1167 | `_tg_wizard_close` | `Exception` | wide | bare-pure |  |
| 1194 | `_tg_state_of` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1212 | `_tg_state_of` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1229 | `_tg_code_length` | `Exception` | wide | bare-pure |  |
| 1245 | `_tg_code_length` | `(TypeError, ValueError)` | narrow | bare-pure |  |

### `core/browse_pins.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 86 | `_browse_pins_load` | `FileNotFoundError` | narrow | bare-pure |  |

### `core/config.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 545 | `_keyword_dir_match` | `Exception` | wide | bare-fallback |  |
| 858 | `_sum_human` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 949 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 957 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 964 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 973 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 980 | `_extract_flood_wait_seconds` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 1013 | `_tg_err` | `Exception` | wide | bare-pure |  |

### `core/cooldown.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 112 | `_load` | `FileNotFoundError` | narrow | bare-pure |  |

### `core/kurigram_backend.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 144 | `__init__` | `OSError` | narrow | bare-pure |  |
| 277 | `find_file` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 286 | `find_file` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 559 | `file_row_to_rec` | `Exception` | wide | bare-fallback |  |
| 652 | `__init__` | `OSError` | narrow | bare-pure |  |
| 745 | `_seed_admin_from_saved_credentials` | `Exception` | wide | bare-fallback |  |
| 910 | `_session_names` | `OSError` | narrow | bare-pure |  |
| 919 | `_chmod_sessions` | `OSError` | narrow | bare-pure |  |
| 921 | `_chmod_sessions` | `OSError` | narrow | bare-pure |  |
| 1040 | `_client_for` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 1058 | `_register_handlers` | `Exception` | wide | bare-pure |  |
| 1152 | `on_chat_visibility_changed` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1525 | `_publish_task` | `Exception` | wide | bare-pure |  |
| 1563 | `_hash_and_mark` | `Exception` | wide | bare-fallback |  |
| 1732 | `_run_download` | `OSError` | narrow | bare-pure |  |
| 1784 | `start_download_multiple` | `Exception` | wide | bare-fallback |  |
| 1933 | `fetch_file_bytes` | `OSError` | narrow | bare-pure |  |
| 1977 | `_fetch_thumb_remote` | `OSError` | narrow | bare-pure |  |
| 2177 | `wizard_reset` | `Exception` | wide | bare-pure |  |
| 2234 | `_wizard_finish` | `Exception` | wide | bare-pure |  |

### `core/logging.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 48 | `__init__` | `OSError` | narrow | bare-pure |  |
| 64 | `_load` | `ValueError` | narrow | bare-pure |  |
| 76 | `_load` | `Exception` | wide | bare-pure |  |
| 87 | `_persist` | `OSError` | narrow | bare-pure |  |
| 91 | `_persist` | `Exception` | wide | bare-pure |  |
| 136 | `emit` | `Exception` | wide | bare-pure |  |
| 173 | `publish` | `asyncio.QueueFull` | narrow | bare-fallback |  |
| 177 | `publish` | `Exception` | wide | bare-pure |  |

### `core/paths.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 109 | `_ensure_dirs` | `OSError` | narrow | bare-pure |  |
| 131 | `_move_with_symlink` | `OSError` | narrow | bare-fallback |  |
| 148 | `_rebuild_dangling_link` | `OSError` | narrow | bare-fallback |  |
| 189 | `_rewrite_download_paths` | `OSError` | narrow | bare-pure |  |
| 204 | `_rewrite_download_paths` | `Exception` | wide | bare-fallback |  |
| 219 | `_clean_dead` | `OSError` | narrow | bare-pure |  |
| 248 | `migrate` | `OSError` | narrow | bare-pure |  |

### `core/rqbit_client.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 65 | `rqbit_auth` | `OSError` | narrow | bare-pure |  |

### `core/signed_url.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 39 | `_load_secret` | `Exception` | wide | bare-pure |  |

### `core/state.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 233 | `_trigger_flood_wait` | `(ValueError, TypeError)` | narrow | bare-fallback |  |
| 452 | `_throttle_config_load` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 458 | `_throttle_config_load` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 465 | `_throttle_config_load` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 576 | `_flood_wait_timer_loop` | `asyncio.CancelledError` | narrow | bare-pure | hot |
| 598 | `_ensure_flood_wait_timer` | `RuntimeError` | narrow | bare-pure |  |
| 691 | `_archive_load` | `FileNotFoundError` | narrow | bare-pure |  |
| 788 | `_archive_config_load` | `FileNotFoundError` | narrow | bare-pure |  |
| 840 | `_subs_load` | `FileNotFoundError` | narrow | bare-pure |  |
| 875 | `_watch_seen_load` | `FileNotFoundError` | narrow | bare-pure | hot |
| 893 | `_notify_config_load` | `Exception` | wide | bare-pure |  |
| 920 | `_notify_config_save` | `Exception` | wide | bare-pure |  |
| 955 | `_openlist_update_base_url` | `Exception` | wide | bare-fallback |  |
| 985 | `_openlist_load` | `FileNotFoundError` | narrow | bare-pure |  |
| 1008 | `_openlist_clear` | `FileNotFoundError` | narrow | bare-pure |  |
| 1259 | `_custom_notes_load` | `FileNotFoundError` | narrow | bare-pure |  |
| 1287 | `_downloaded_registry_load` | `FileNotFoundError` | narrow | bare-pure |  |

### `core/task_registry.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 57 | `exception` | `BaseException` | wide | bare-pure |  |
| 97 | `_finalize` | `BaseException` | wide | bare-pure |  |

### `core/templates.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 100 | `_stages` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 107 | `_pct` | `(TypeError, ValueError, ZeroDivisionError)` | narrow | bare-pure |  |

### `routers/api.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 181 | `api_files_check_dedup` | `Exception` | wide | bare-fallback |  |
| 211 | `api_files_check_dedup` | `Exception` | wide | bare-pure |  |
| 417 | `api_tg_quick_download` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 485 | `api_tg_quick_download` | `Exception` | wide | bare-fallback |  |
| 633 | `_preview_thumb_response` | `Exception` | wide | bare-fallback |  |
| 662 | `preview_file` | `Exception` | wide | bare-pure |  |
| 691 | `preview_file` | `Exception` | wide | bare-pure |  |

### `routers/archive.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 171 | `archive_cancel` | `Exception` | wide | bare-fallback |  |
| 200 | `api_archive_failed_summary` | `Exception` | wide | bare-pure |  |
| 268 | `api_archive_retry_failed` | `Exception` | wide | bare-fallback | hot |
| 397 | `api_archive_failed_dismiss` | `Exception` | wide | bare-fallback |  |
| 487 | `archive_config_post` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 494 | `archive_config_post` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 499 | `archive_config_post` | `(TypeError, ValueError)` | narrow | bare-pure |  |

### `routers/auth.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 47 | `login_submit` | `Exception` | wide | bare-pure |  |
| 144 | `auth_password` | `Exception` | wide | bare-pure |  |

### `routers/browse.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 140 | `browse_set_pins` | `Exception` | wide | bare-fallback |  |
| 166 | `browse_set_pins_bulk` | `Exception` | wide | bare-fallback |  |
| 192 | `browse_clear_pins` | `Exception` | wide | bare-fallback |  |
| 239 | `browse_watch_rules_set` | `Exception` | wide | bare-fallback | hot |
| 313 | `partial_browse_files` | `ValueError` | narrow | bare-fallback |  |
| 346 | `browse_link_download` | `Exception` | wide | bare-fallback |  |
| 398 | `_link_dup_of` | `Exception` | wide | bare-fallback |  |
| 405 | `_link_dup_of` | `Exception` | wide | bare-fallback |  |
| 423 | `browse_link_resolve` | `Exception` | wide | bare-fallback |  |
| 512 | `browse_link_thumbs` | `Exception` | wide | bare-fallback |  |
| 544 | `browse_download` | `Exception` | wide | bare-fallback |  |
| 568 | `browse_download` | `Exception` | wide | bare-fallback |  |
| 581 | `browse_download` | `(TypeError, ValueError)` | narrow | bare-pure |  |

### `routers/ext_m3u8.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 69 | `ext_m3u8_resolve` | `Exception` | wide | bare-fallback |  |
| 92 | `ext_m3u8_submit` | `Exception` | wide | bare-fallback |  |
| 147 | `ext_m3u8_tasks` | `(ValueError, TypeError)` | narrow | bare-fallback |  |
| 164 | `ext_m3u8_cancel` | `Exception` | wide | bare-fallback |  |
| 189 | `ext_m3u8_retry` | `Exception` | wide | bare-fallback | hot |
| 230 | `ext_m3u8_delete` | `Exception` | wide | bare-fallback |  |
| 264 | `portal_m3u8_tasks` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 283 | `portal_m3u8_submit` | `Exception` | wide | bare-fallback |  |
| 327 | `portal_m3u8_submit` | `Exception` | wide | bare-fallback |  |
| 359 | `portal_m3u8_cancel` | `Exception` | wide | bare-fallback |  |
| 374 | `portal_m3u8_retry` | `Exception` | wide | bare-fallback | hot |
| 389 | `portal_m3u8_delete` | `Exception` | wide | bare-fallback |  |

### `routers/library.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 207 | `_attach_cloud_frame_thumb` | `Exception` | wide | bare-pure |  |
| 256 | `library_cloud_frame_batch` | `Exception` | wide | bare-fallback |  |
| 391 | `library_cloud_cover_candidates` | `Exception` | wide | bare-fallback |  |
| 402 | `library_cloud_cover_candidates` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 434 | `library_cloud_cover_select` | `Exception` | wide | bare-fallback |  |
| 515 | `partial_cloud_cards` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 519 | `partial_cloud_cards` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 1117 | `library_cloud_retrieve_cancel` | `Exception` | wide | bare-fallback |  |
| 1296 | `api_cloud_move` | `Exception` | wide | bare-pure |  |

### `routers/media.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 49 | `_uid_remote_path` | `Exception` | wide | bare-pure |  |
| 64 | `_uid_local_path` | `Exception` | wide | bare-pure |  |
| 67 | `_uid_local_path` | `Exception` | wide | bare-pure |  |
| 85 | `signed_media` | `Exception` | wide | bare-fallback |  |
| 119 | `signed_media` | `Exception` | wide | bare-pure |  |

### `routers/rename.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 44 | `rename_models` | `Exception` | wide | bare-pure |  |
| 56 | `rename_scan` | `Exception` | wide | bare-pure |  |
| 87 | `rename_dirs` | `Exception` | wide | bare-pure |  |

### `routers/subscriptions.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 47 | `api_subscriptions_add` | `(ValueError, TypeError)` | narrow | bare-fallback |  |
| 100 | `api_subscriptions_update` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 130 | `api_subscriptions_reorder` | `(TypeError, ValueError)` | narrow | bare-fallback |  |

### `routers/system.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 46 | `gen` | `ValueError` | narrow | bare-fallback |  |
| 53 | `gen` | `asyncio.TimeoutError` | narrow | bare-fallback |  |
| 55 | `gen` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 76 | `gen` | `Exception` | wide | bare-pure |  |
| 82 | `gen` | `asyncio.TimeoutError` | narrow | bare-fallback |  |
| 84 | `gen` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 170 | `tg_login_step1` | `Exception` | wide | bare-fallback |  |
| 221 | `tg_login_step2` | `Exception` | wide | bare-fallback |  |
| 260 | `tg_login_step3` | `Exception` | wide | bare-fallback |  |
| 393 | `openlist_logout` | `Exception` | wide | bare-pure |  |
| 446 | `backend_switch` | `Exception` | wide | bare-fallback |  |
| 457 | `backend_switch` | `Exception` | wide | bare-pure |  |
| 467 | `backend_kurigram_credentials` | `Exception` | wide | bare-fallback |  |
| 493 | `backend_kurigram_backfill` | `Exception` | wide | bare-fallback |  |
| 686 | `api_notify_save_config` | `Exception` | wide | bare-fallback |  |
| 705 | `api_notify_save_config` | `(ValueError, TypeError)` | narrow | bare-pure |  |
| 733 | `api_notify_test_send` | `Exception` | wide | bare-fallback |  |

### `routers/tasks.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 43 | `_filter_tasks` | `ValueError` | narrow | bare-pure |  |
| 52 | `_page_slice` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 56 | `_page_slice` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 406 | `upload_saved` | `Exception` | wide | bare-fallback |  |

### `services/archive_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 254 | `_archive_worker` | `_OpenListAuthErr` | narrow | bare-fallback |  |
| 388 | `_archive_worker` | `Exception` | wide | bare-pure |  |
| 393 | `_archive_worker` | `Exception` | wide | bare-pure |  |
| 468 | `_ol_thumb_of_uid` | `Exception` | wide | bare-pure |  |
| 475 | `_ol_thumb_of_uid` | `Exception` | wide | bare-pure |  |
| 643 | `_raw_files_map` | `Exception` | wide | bare-fallback |  |
| 731 | `_heal_cloud_rows` | `Exception` | wide | bare-fallback |  |
| 803 | `_cloud_scan_roots` | `Exception` | wide | bare-fallback |  |
| 1078 | `_cloud_archive_rows` | `Exception` | wide | bare-fallback |  |
| 1083 | `_cloud_archive_rows` | `Exception` | wide | bare-pure |  |
| 1355 | `_check_file_dedup` | `Exception` | wide | bare-fallback |  |
| 1994 | `_archive_heal_false_failures` | `_OpenListAuthErr` | narrow | bare-pure |  |
| 2057 | `_account_local_index` | `Exception` | wide | bare-fallback |  |
| 2063 | `_account_local_index` | `Exception` | wide | bare-pure |  |
| 2071 | `_account_local_index` | `Exception` | wide | bare-pure |  |
| 2194 | `_archive_reconcile_local_cleanup` | `_OpenListAuthErr` | narrow | bare-pure |  |
| 2261 | `_auto_archive_loop` | `asyncio.CancelledError` | narrow | bare-pure | hot |

### `services/backup_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 41 | `_deploy_backup_files` | `OSError` | narrow | bare-pure |  |

### `services/browse_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 226 | `_link_row_of` | `(TypeError, ValueError, OSError)` | narrow | bare-fallback |  |
| 301 | `_browse_links` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 335 | `_browse_links` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 424 | `_link_index_load` | `FileNotFoundError` | narrow | bare-pure |  |
| 526 | `_link_archive_state` | `Exception` | wide | bare-fallback |  |
| 537 | `_link_archive_state` | `Exception` | wide | bare-pure |  |
| 558 | `_link_archive_state` | `Exception` | wide | bare-fallback |  |
| 565 | `_link_archive_state` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 585 | `_link_rec_candidate` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 590 | `_link_rec_candidate` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 719 | `_resolve_link_thumbs` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 767 | `_resolve_link_thumbs` | `Exception` | wide | bare-fallback |  |
| 926 | `_browse_rows` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 1037 | `_browse_files` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 1073 | `prewarm_browse_cache` | `asyncio.CancelledError` | narrow | bare-pure |  |
| 1075 | `prewarm_browse_cache` | `Exception` | wide | bare-pure |  |
| 1079 | `prewarm_browse_cache` | `asyncio.CancelledError` | narrow | bare-pure |  |

### `services/bt_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 182 | `bt_config_load` | `(OSError, ValueError)` | narrow | bare-fallback |  |
| 215 | `_bt_tasks_load` | `(OSError, ValueError)` | narrow | bare-pure |  |
| 240 | `get_bt_tasks` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 360 | `submit_bt` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 368 | `submit_bt` | `(RqbitError, TypeError, ValueError)` | narrow | bare-pure |  |
| 385 | `cancel_bt_task` | `(RqbitError, TypeError, ValueError)` | narrow | bare-pure |  |
| 421 | `_bt_prune_empty_dirs` | `OSError` | narrow | bare-pure |  |
| 584 | `_bt_expire_task` | `(RqbitError, TypeError, ValueError)` | narrow | bare-pure |  |
| 614 | `bt_sweep_once` | `(TypeError, ValueError)` | narrow | bare-pure | hot |
| 638 | `bt_sweep_once` | `(RqbitError, TypeError, ValueError)` | narrow | bare-pure | hot |
| 658 | `bt_sweep_once` | `RqbitError` | narrow | bare-pure | hot |
| 680 | `bt_sweep_once` | `(TypeError, ValueError)` | narrow | bare-fallback | hot |
| 695 | `bt_sweep_once` | `Exception` | wide | bare-fallback | hot |
| 708 | `bt_sweep_once` | `Exception` | wide | bare-pure | hot |

### `services/derivative_queue.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 60 | `_env_int` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 68 | `_env_float` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 110 | `load` | `FileNotFoundError` | narrow | bare-pure |  |
| 381 | `worker_loop` | `BaseException` | wide | bare-pure | hot |
| 387 | `worker_loop` | `asyncio.TimeoutError` | narrow | bare-fallback | hot |
| 389 | `worker_loop` | `asyncio.CancelledError` | narrow | bare-pure | hot |
| 484 | `bootstrap_from_archive_jobs` | `Exception` | wide | bare-fallback |  |

### `services/disk_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 139 | `_disk_scan_subtree` | `OSError` | narrow | bare-fallback |  |
| 146 | `_disk_scan_subtree` | `OSError` | narrow | bare-fallback |  |

### `services/doctor_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 115 | `_doctor_probe_tdlib` | `Exception` | wide | bare-pure |  |
| 184 | `_doctor_probe_openlist` | `(asyncio.TimeoutError, Exception)` | wide | bare-fallback |  |
| 195 | `_doctor_probe_openlist` | `(asyncio.TimeoutError, Exception)` | wide | bare-fallback |  |
| 252 | `_doctor_probe_local_storage` | `Exception` | wide | bare-fallback |  |
| 326 | `_doctor_probe_bt_engine` | `asyncio.TimeoutError` | narrow | bare-fallback |  |
| 328 | `_doctor_probe_bt_engine` | `Exception` | wide | bare-fallback |  |
| 336 | `_doctor_probe_bt_engine` | `Exception` | wide | bare-fallback |  |
| 341 | `_doctor_probe_bt_engine` | `Exception` | wide | bare-fallback |  |
| 347 | `_doctor_probe_bt_engine` | `Exception` | wide | bare-fallback |  |

### `services/local_thumb_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 59 | `_local_thumb_cache_path` | `OSError` | narrow | bare-fallback |  |
| 69 | `_local_thumb_prune` | `OSError` | narrow | bare-pure |  |
| 78 | `_local_thumb_prune` | `OSError` | narrow | bare-pure |  |
| 84 | `_local_thumb_prune` | `OSError` | narrow | bare-pure |  |
| 118 | `_local_thumb_file` | `OSError` | narrow | bare-pure |  |
| 135 | `_local_thumb_file` | `OSError` | narrow | bare-pure |  |
| 150 | `_local_thumb_file` | `OSError` | narrow | bare-pure |  |
| 159 | `_local_thumb_file` | `OSError` | narrow | bare-pure |  |

### `services/m3u8_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 98 | `get_or_create_ext_token` | `Exception` | wide | bare-pure |  |
| 241 | `parse_m3u8_content` | `Exception` | wide | bare-fallback |  |
| 367 | `_clean_old_m3u8_tasks` | `Exception` | wide | bare-pure |  |
| 508 | `_download_worker` | `Exception` | wide | bare-pure |  |
| 521 | `_download_worker` | `Exception` | wide | bare-fallback |  |
| 758 | `_download_worker` | `asyncio.CancelledError` | narrow | bare-fallback |  |
| 765 | `_download_worker` | `Exception` | wide | bare-fallback |  |
| 941 | `cancel_m3u8_task` | `Exception` | wide | bare-pure |  |
| 1001 | `reset_ext_token` | `OSError` | narrow | bare-pure |  |
| 1059 | `_safe_remove_task_dir` | `OSError` | narrow | bare-pure |  |
| 1105 | `sweep_m3u8_tmp_dirs` | `OSError` | narrow | bare-pure | hot |
| 1123 | `sweep_m3u8_tmp_dirs` | `(TypeError, ValueError)` | narrow | bare-fallback | hot |
| 1131 | `sweep_m3u8_tmp_dirs` | `OSError` | narrow | bare-fallback | hot |

### `services/media_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 87 | `_thumb_heal_local_bytes` | `OSError` | narrow | bare-fallback |  |

### `services/notification_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 35 | `_spawn_notification` | `TypeError` | narrow | bare-fallback |  |
| 77 | `_send_via_bot` | `Exception` | wide | bare-pure |  |
| 133 | `_dispatch_notification` | `TypeError` | narrow | bare-fallback |  |

### `services/openlist_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 56 | `_openlist_api_login` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 137 | `_openlist_relogin_load_once` | `FileNotFoundError` | narrow | bare-pure |  |
| 146 | `_openlist_relogin_load_once` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 174 | `_openlist_relogin_reset` | `Exception` | wide | bare-pure |  |
| 345 | `_openlist_env` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 401 | `_openlist_relocate_after_rename` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 481 | `_openlist_stat_ex` | `Exception` | wide | bare-fallback |  |
| 488 | `_openlist_stat_ex` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 605 | `_openlist_list_all` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 730 | `_openlist_tree_build` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 762 | `_openlist_tree_locate` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 903 | `gen` | `Exception` | wide | bare-pure |  |
| 1152 | `_is_internal_thumb_host` | `(IndexError, ValueError)` | narrow | bare-pure |  |
| 1166 | `_openlist_thumb_allowed_hosts` | `ValueError` | narrow | bare-fallback |  |
| 1231 | `openlist_fetch_thumb` | `ValueError` | narrow | bare-pure |  |
| 1401 | `_openlist_mtime_epoch` | `Exception` | wide | bare-pure |  |
| 1407 | `_openlist_mtime_epoch` | `ValueError` | narrow | bare-pure |  |
| 1789 | `openlist_download_to_file` | `OSError` | narrow | bare-pure |  |
| 1795 | `openlist_download_to_file` | `OSError` | narrow | bare-pure |  |

### `services/rename_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 349 | `archive_default_root` | `Exception` | wide | bare-pure |  |
| 507 | `scan_local` | `OSError` | narrow | bare-pure |  |
| 590 | `extract_montage` | `Exception` | wide | bare-pure |  |
| 647 | `fetch_models` | `Exception` | wide | bare-fallback |  |
| 728 | `_process_one` | `Exception` | wide | bare-fallback |  |

### `services/retrieve_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 132 | `_retrieve_worker` | `OSError` | narrow | bare-fallback |  |
| 192 | `_retrieve_worker` | `asyncio.CancelledError` | narrow | bare-fallback |  |
| 201 | `_retrieve_worker` | `Exception` | wide | bare-pure |  |
| 212 | `_retrieve_worker` | `OSError` | narrow | bare-fallback |  |
| 252 | `_retrieve_parts_cleanup` | `OSError` | narrow | bare-pure |  |

### `services/storage_provider.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 65 | `load` | `FileNotFoundError` | narrow | bare-pure |  |
| 177 | `thumb_url` | `Exception` | wide | bare-fallback |  |

### `services/subscription_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 60 | `_render_dir_template` | `(ValueError, TypeError)` | narrow | bare-fallback |  |
| 81 | `_render_dir_template` | `(ValueError, TypeError)` | narrow | bare-fallback |  |
| 234 | `_subs_json_body` | `Exception` | wide | bare-pure |  |

### `services/task_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 82 | `_task_sort_key` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 168 | `_downloads_dir_scan` | `OSError` | narrow | bare-pure |  |
| 353 | `_to_task` | `(TypeError, ValueError, ZeroDivisionError)` | narrow | bare-fallback |  |
| 362 | `_to_task` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 369 | `_to_task` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 381 | `_to_task` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 399 | `_to_task` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 554 | `_is_real_task` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 574 | `_build_tasks` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 925 | `_tg_account_state` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 1055 | `_record_disk_sample` | `Exception` | wide | bare-fallback |  |
| 1142 | `_dashboard_stats` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1252 | `_dashboard_stats` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1288 | `_dashboard_stats` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1722 | `_resolve_links_to_files` | `Exception` | wide | bare-pure |  |
| 1737 | `_resolve_links_to_files` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1746 | `_resolve_links_to_files` | `Exception` | wide | bare-fallback |  |

### `services/throttle_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 293 | `throttle_save_config` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 541 | `_release_batch` | `Exception` | wide | bare-pure |  |
| 656 | `_ensure_loop` | `RuntimeError` | narrow | bare-pure | hot |

### `services/thumb_common.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 63 | `grab_frame` | `Exception` | wide | bare-pure |  |

### `services/thumb_frame_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 85 | `image_stats` | `Exception` | wide | bare-fallback |  |
| 108 | `_stats_via_ffmpeg` | `Exception` | wide | bare-pure |  |
| 145 | `_load_verdicts` | `Exception` | wide | bare-pure |  |
| 152 | `_save_verdicts` | `Exception` | wide | bare-pure |  |
| 176 | `seek_points` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 203 | `extract_best_frame` | `OSError` | narrow | bare-pure |  |
| 222 | `extract_best_frame` | `Exception` | wide | bare-pure |  |
| 227 | `extract_best_frame` | `OSError` | narrow | bare-pure |  |
| 235 | `_prune_cache` | `OSError` | narrow | bare-pure |  |
| 243 | `_prune_cache` | `OSError` | narrow | bare-pure |  |
| 253 | `_prune_cache` | `OSError` | narrow | bare-pure |  |
| 268 | `_store_cache` | `OSError` | narrow | bare-pure |  |
| 279 | `cached_frame` | `OSError` | narrow | bare-pure |  |
| 326 | `_lookup_source` | `Exception` | wide | bare-pure |  |
| 344 | `_lookup_source` | `Exception` | wide | bare-pure |  |
| 368 | `_cloud_direct_url` | `Exception` | wide | bare-pure |  |
| 427 | `frame_replacement` | `Exception` | wide | bare-pure |  |
| 489 | `_run_cloud_frame` | `Exception` | wide | bare-fallback |  |
| 582 | `_worker` | `asyncio.QueueEmpty` | narrow | bare-pure |  |
| 594 | `_worker` | `Exception` | wide | bare-fallback |  |
| 672 | `candidate_seek_points` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 676 | `candidate_seek_points` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 745 | `_one` | `Exception` | wide | bare-pure |  |
| 750 | `_one` | `OSError` | narrow | bare-pure |  |
| 809 | `_prune_cover_jobs` | `OSError` | narrow | bare-pure |  |
| 842 | `cover_job_status` | `(TypeError, ValueError)` | narrow | bare-fallback |  |
| 884 | `_download_temp` | `OSError` | narrow | bare-pure |  |
| 934 | `_run_cover_job` | `Exception` | wide | bare-fallback |  |
| 943 | `_run_cover_job` | `OSError` | narrow | bare-pure |  |
| 954 | `cover_cleanup_loop` | `Exception` | wide | bare-pure | hot |
| 994 | `cover_candidate_frame` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 1001 | `cover_candidate_frame` | `(OSError, KeyError)` | narrow | bare-pure |  |
| 1051 | `cloud_card_meta` | `Exception` | wide | bare-fallback |  |

### `services/watch_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 89 | `_tg_authorized` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 144 | `_enqueue_new` | `(TypeError, ValueError)` | narrow | bare-pure |  |
| 180 | `_enqueue_new` | `Exception` | wide | bare-pure |  |
| 702 | `_auto_rename_archived_job` | `Exception` | wide | bare-pure |  |
| 738 | `_auto_rename_archived_job` | `Exception` | wide | bare-pure |  |
| 779 | `sync_chat_custom_notes` | `Exception` | wide | bare-pure |  |

### `services/watermark_service.py`

| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |
|---:|---|---|---|---|---|
| 353 | `_enqueue_waiting_disk_links` | `Exception` | wide | bare-fallback |  |
| 361 | `_enqueue_waiting_disk_links` | `Exception` | wide | bare-fallback |  |

## 显式豁免明细

（无）

