# `batch_video_i2v.py` 使用说明

[scripts/batch_video_i2v.py](../scripts/batch_video_i2v.py) 用于通过 `gflow video i2v` 串行批量生成图生视频（MP4），支持“仅首帧”和“首尾帧插值”两种模式，提供提交前全量离线预检、断点续跑与防重复扣费保护。

---

## 1. 前置准备

1. 在仓库根目录确认 `gflow` 已完成登录：

   ```bash
   uv run gflow auth status
   ```

2. 准备本地图片与提示词文件（默认读取首帧所在目录下的 `a.txt`，UTF-8 编码，非空）：

   ```text
   work/
   ├── start/
   │   ├── a.txt      # 动作提示词（可用 --prompt-file 覆盖）
   │   ├── 001.png
   │   └── 002.jpg
   └── end/           # 可选：首尾帧模式时按完整文件名（含扩展名）一一配对
       ├── 001.png
       └── 002.jpg
   ```

   - 支持格式：`PNG`、`JPEG`、`WebP`、`GIF`，单张上限 `20 MiB`（预检校验文件头魔数与文件大小）。
   - 目录模式会自动忽略以 `.` 开头的隐藏文件。
   - 若首尾帧目录存在缺配、多余文件、损坏图片或同主名冲突（例如同时存在 `001.png` 和 `001.jpg`），会在提交前报错退出（退出码 `2`），不会创建输出目录或消耗积分。

---

## 2. 常用命令

以下示例均在仓库根目录运行：

```bash
# 1) 单条任务预演（不花积分、不创建输出目录）
uv run python scripts/batch_video_i2v.py \
  --initial-frame ./start/001.png \
  --end-frame ./end/001.png \
  --dry-run --json

# 2) 目录批量预演（仅首帧：省略 --end-frame-dir）
uv run python scripts/batch_video_i2v.py \
  --initial-frame-dir ./start \
  --dry-run --json

# 3) 目录首尾帧正式生成（每条报价上限 10 积分）
uv run python scripts/batch_video_i2v.py \
  --initial-frame-dir ./start \
  --end-frame-dir ./end \
  --aspect 16:9 \
  --model omni-flash \
  --max-credits 10

# 4) 指定自定义提示词、输出目录、账号配置与 Flow 项目
uv run python scripts/batch_video_i2v.py \
  --initial-frame-dir ./start \
  --prompt-file ./motion.txt \
  --output-dir ./out-v1 \
  --profile my-profile \
  --project <PROJECT_ID>

# 5) 查询磁盘与清单进度（不依赖 a.txt，不花积分）
uv run python scripts/batch_video_i2v.py \
  --initial-frame-dir ./start \
  --end-frame-dir ./end \
  --status --json
```

---

## 3. 参数一览

| 参数 | 说明 | 默认值 |
|---|---|---|
| `--initial-frame FILE` | 单张本地首帧（与 `--initial-frame-dir` 二选一，必填） | — |
| `--initial-frame-dir DIR` | 本地首帧目录（与 `--initial-frame` 二选一，必填） | — |
| `--end-frame FILE` | 单张本地尾帧（仅配合 `--initial-frame` 使用） | 无（仅首帧） |
| `--end-frame-dir DIR` | 本地尾帧目录，按完整文件名配对（仅配合 `--initial-frame-dir`） | 无（仅首帧） |
| `--prompt-file FILE` | UTF-8 动作提示词文件 | `<首帧目录>/a.txt` |
| `--output-dir DIR` | MP4 与 `batch_manifest.tsv` 输出目录 | `<首帧目录>/out-video` |
| `--aspect` | 画幅：`9:16` / `16:9` | `9:16` |
| `--model` | `omni-flash` / `omni-1.2-flash` / `omni-1.2` / `veo-lite` / `veo-fast` / `veo-quality` / `veo-lite-lp` | `omni-flash` |
| `--duration INT` | 时长（秒）：Veo 3.1 为 `4/6/8`；`omni-flash` 为 `4/6/8/10`；`omni-1.2` / `omni-1.2-flash` 为 `3–15`（带尾帧上限 `10`） | 由 Flow 默认 |
| `--max-credits INT` | 单条视频报价上限（`>= 0`） | 沿用 `gflow` 配置（如 `GFLOW_CLI_MAX_CREDITS`） |
| `--profile NAME` | 指定 `gflow` profile | 默认 profile |
| `--project ID` | 指定已有 Flow 项目 ID | 沿用 `gflow` 默认 |
| `--dry-run` / `--status` | 离线预演 / 查询磁盘与清单状态（互斥） | 正式执行 |
| `--json` | 输出 JSON（仅可配合 `--dry-run` 或 `--status`） | 文本输出 |
| `--rerun-missing` | 补跑清单为 `OK` 但本地 MP4 已被移除的条目 | 关闭 |
| `--retry-moderation` | 重试审核拒绝（`FAIL_MODERATION`）的条目 | 关闭 |
| `--retry-interrupted` | 重试中断未完成（`STARTED`）且本地无目标文件的条目 | 关闭 |
| `--retry-uncertain` | 重试扣费状态不确定（`FAIL_UNCERTAIN`）且本地无目标文件的条目 | 关闭 |

---

## 4. 输出、续跑与防重复扣费规则

- **输出命名**：每条视频保存为 `<首帧主名>.mp4`，执行记录持久化在 `<output-dir>/batch_manifest.tsv`（使用 `fsync` 落盘，并通过目录锁防止同目录并发写坏清单）。
- **防止串批**：同一 `--output-dir` 下若某条输出对应的规范化输入路径（首帧或尾帧）发生变化，脚本会拒绝覆盖并报错。更改提示词、模型、画幅或替换素材做对照时，请指定新的 `--output-dir`。
- **断点续跑**：重复执行同一命令即可自动跳过已完成条目；各状态处理规则如下：

| `--status` 状态 | 清单 `status` | 默认续跑行为 | 恢复方式 |
|---|---|---|---|
| `pending` | （无记录） | 自动运行 | 直接续跑 |
| `done` | `OK`（且磁盘存在非空 MP4） | 自动跳过 | — |
| `ok_missing_on_disk` | `OK`（文件已被移走/删除） | 自动跳过 | 如需重新生成，加 `--rerun-missing` |
| `failed` | `FAIL`（`gflow` 确认 `charged="no"`） | **自动重试** | 修复原因（如提高 `--max-credits`、重新登录）后直接续跑 |
| `uncertain_failure` | `FAIL_UNCERTAIN`（轮询超时、下载失败、输出异常等扣费状态不确定） | **跳过，不自动重跑** | 先核对 Flow 历史与积分，确认需重提交且本地无目标文件后加 `--retry-uncertain` |
| `moderation_blocked` | `FAIL_MODERATION`（提交前或提交后触发内容安全审核） | **跳过，不自动重跑** | 调整提示词或素材后加 `--retry-moderation` |
| `interrupted` | `STARTED`（运行中被 Ctrl-C 或信号中断） | **跳过，不自动重跑** | 先核对 Flow 历史与磁盘，确认需重提交且本地无目标文件后加 `--retry-interrupted` |
| `empty_file` / `failed_with_file` | 磁盘存在 0 字节文件或失败残留文件 | **跳过，不覆盖** | 核对后手动移走或删除该文件，再用 `--dry-run` 检查计划 |

- **批次级致命错误提前中止**：若执行中遇到认证失败（`3`/`8`）、余额不足（`37`）、超出 `--max-credits` 上限（`45`）、配置/锁冲突（`11`）或参数/用法错误（`2`）等批次级致命退出码，脚本会立即停止后续提交，剩余未执行条目保持 `pending`，修复问题后直接续跑即可。

---

## 5. 脚本退出码

| 退出码 | 含义 |
|---|---|
| `0` | 全部计划任务成功，或无可运行项且无未解决状态，或 `--dry-run` / `--status` 成功 |
| `1` | 至少一条任务失败，或存在未解决条目（`uncertain_failure` / `moderation_blocked` / `interrupted` / `empty_file` / `failed_with_file`） |
| `2` | 预检失败、参数错误、清单格式或输入映射冲突、文件读写错误（未提交任何任务） |
| `130` | 用户中断（`Ctrl-C`）或子进程被信号终止 |

---

## 相关文档

- [README.zh-CN.md（快速开始与批处理概览）](../README.zh-CN.md)
- [ERRORS.md（`gflow` 退出码与错误语义）](ERRORS.md)
- [BROWSER_MODES.md（有头/无头浏览器策略）](BROWSER_MODES.md)
