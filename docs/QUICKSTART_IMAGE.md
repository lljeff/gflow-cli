# 从 0 到生成图片操作步骤（简洁版）

## 0. 前提条件

- 已安装 **Google Chrome** 和 **`uv`**（Python 3.11+ 由 `uv` 自动管理）
- 拥有可访问 Google Flow 的 Google 账号（支持地区网络）

---

## 1. 安装环境（二选一）

**方式 A：在源码仓库运行（需要跑 [scripts/batch_generate.py](../scripts/batch_generate.py) 批处理时选这个）**

```bash
git clone <仓库地址> && cd gflow-cli
uv sync
uv run playwright install chromium
```

> 后续命令前缀用 `uv run gflow ...`；方式 B 直接用 `gflow ...`。

**方式 B：仅安装命令行工具**

```bash
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium
```

---

## 2. 登录 Flow（只需一次）

如需走代理，先设置环境变量：

```bash
export GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897   # 无代理可跳过
```

打开 Chrome 登录：

```bash
uv run gflow auth login --browser chrome
```

在弹出的 Chrome 中登录 Google 账号并确认进入 Flow 页面，回到终端等待保存完成。

---

## 3. 验证会话

```bash
uv run gflow auth status
```

看到当前 profile 会话有效即可继续。

---

## 4. 生成图片

### 4.1 单张文生图（`t2i`）

```bash
uv run gflow image t2i "a sunlit cafe table with iced coffee, 35mm film photo" \
  --aspect 9:16 \
  --out-file ./hero.png
```

### 4.2 单张图生图（`i2i`）

```bash
uv run gflow image i2i "keep subject, match pose, soft natural light" \
  --ref ./char.png \
  --ref ./pose.png \
  --aspect 9:16 \
  --out-file ./result.png
```

- 模型默认 `nano2`（可用 `--model nano-pro` / `nano2-lite`）
- 画幅可选：`9:16`、`16:9`、`1:1`、`4:3`、`3:4`
- 生成数量默认 1 张（可用 `-n 1..4`）

### 4.3 批量生成（人物 × 动作 × 可选服装）

**1）准备目录**（PNG 格式，单张 ≤ 20 MiB；服装目录 `o/` 可选）

```text
assets/
├── a.txt          # UTF-8 提示词（必填，非空）
├── c01.png        # 人物图（多个人物请用不同前缀，如 alice.png / bob.png）
├── p/
│   ├── p1.png     # 动作图
│   └── p2.png
└── o/             # 可选：服装图
    └── look1.png
```

**2）离线预演**（不发请求、不建输出目录）

```bash
uv run python scripts/batch_generate.py \
  --char-dir ./assets \
  --outfit-dir ./assets/o \
  --dry-run --json
```

> 不用服装时去掉 `--outfit-dir ./assets/o`。

**3）正式生成**（多组合建议加 `--project <PROJECT_ID>` 复用项目、避免重复上传）

```bash
uv run python scripts/batch_generate.py \
  --char-dir ./assets \
  --outfit-dir ./assets/o
```

**4）查看进度 / 续跑**

```bash
# 查看状态
uv run python scripts/batch_generate.py --char-dir ./assets --outfit-dir ./assets/o --status --json

# 断点续跑（直接重跑原命令即可自动跳过已完成项）
uv run python scripts/batch_generate.py --char-dir ./assets --outfit-dir ./assets/o
```

- 重试审核拒绝项：加 `--retry-moderation`
- 重试中断项（确认目标文件不存在）：加 `--retry-interrupted`
- 补跑已删除的成功文件：加 `--rerun-missing`

---

## 5. 输出位置

- 单张指定 `--out-file`：保存在指定路径；未指定则在 `~/Downloads/gflow-cli/`（或 `$GFLOW_CLI_OUTPUT_DIR`）
- 批量脚本：默认输出到 `./assets/out/`，清单为 `./assets/out/batch_manifest.tsv`（可用 `--output-dir` 修改）

---

## 6. 常见故障速查

```bash
uv run gflow auth renew     # 会话过期时无头续期（不行再重跑 auth login）
uv run gflow doctor         # 环境与配置自检（退出码 33 表示有待处理项）
```

---

## 相关文档

- [README.zh-CN.md（总览与网络配置）](../README.zh-CN.md)
- [BATCH_VIDEO_I2V.md（批量图生视频使用说明）](BATCH_VIDEO_I2V.md)
- [ERRORS.md（退出码与错误语义）](ERRORS.md)
