# 第三条边：Astra 审查与课程部署

这是一节面向八年级学生的课程，问题是：在一个长方体内部，连接两个相对顶点的最短直线路径是什么。这里讨论的是**穿过长方体内部**的路线，不是受限于表面的最短路线。

底面是一个 \(3 \times 4\) 的矩形，其对角线长为 \(5\)。这条对角线与垂直高度 \(6\) 构成另一个直角三角形：
\[
L^2 = 25 + 36 = 61,\qquad L = \sqrt{61} \approx 7.81.
\]
沿三条棱行走的路线长为 \(3 + 4 + 6 = 13\)。勾股定理给出直线段的长度；而欧几里得空间中两点之间以直线段最短这一熟知事实，则说明了它为何是最短路径。

加入这节课时，现有示例和精选作品集里还没有长方体对角线主题的影片。这是用新的教学方式讲解一个经典定理。

## 制作流程

`src/sol/` 软件包为保持兼容，继续使用原有的 CLI 名称。其默认模型现为 `gpt-6-astra`，制作流程包含六种角色：意图规划、知识地图、课程设计、数学指导、摄影指导和场景编排。封装程序负责验证并渲染场景。使用 `--evaluator astra_review` 时，会启动一个新的 Astra 会话，独立审查场景源码和抽样帧。若候选结果未通过，系统会根据证据和反馈将其退回相应制作阶段。

此实现使用 Codex CLI 和缓存的 ChatGPT 登录状态。运行 `npm ci` 安装指定版本的兼容运行时；驱动程序会优先使用仓库本地的可执行文件。`M2M_SOL_CODEX` 和 `M2M_SOL_MODEL` 仍可用于显式覆盖配置。运行时固定为 0.156.1：此前安装的 0.146.0 版本曾被 Astra 服务拒绝。按照 CLI 要求，恢复运行时，沙箱和目录选项必须放在 `resume` 子命令之前。缓存哈希包含实际写作模型的信息，避免错误复用由其他模型生成的阶段产物。

```bash
pip install -e ".[dev,render]"
npm ci
codex login
math-to-manim-sol run "为八年级学生讲解长宽高为 3、4、6 的长方体对角线，并用两个直角三角形完成推导" --render -q h --evaluator astra_review --max-repairs 2
```

每次运行都会在 `runs/sol/` 中保留阶段产物、模型调用轨迹、Manim 源码、渲染日志、抽样帧和 Astra 审查记录。公开作品集保存经过整理的场景和媒体文件；原始会话轨迹仅保留在本地。[制作记录](../docs/showcase/the-third-side/production.json) 包含最终评估和审查尝试历史。[审查联系表](../docs/showcase/the-third-side/review-contact-sheet.png) 展示了抽样画面证据。

这部历史影片的审查者是 Astra，此前曾被错误标记为 Jev。它没有调用 TypeSafe。关于当前正式的 TypeSafe 集成，请参阅[真实的 TypeSafe 集成说明](../docs/JEV.md)。这里实现的是推理阶段的修订循环，不是强化学习（RL）权重更新。

## Base44 开发环境

已合并的 Base44 入门 PR 提供的是 Docker Compose 配方，并非托管的 Base44 应用。更新后的配方会运行本课程：

```bash
docker compose -f deployment/docker-compose.base44.yml up --build
# 打开 http://localhost:3000/ 和 http://localhost:3000/health
```

不使用 Docker 时：

```bash
pip install -e ".[api]"
python -m uvicorn deployment.app:app --host 127.0.0.1 --port 3000
```

展示应用只提供经过整理的文件。实时影片生成仍由操作人员通过 CLI 执行，与公开网页和其他模型提供方的 API 分离。现有的 `mythos.api` 仍可通过其独立命令使用。

## 静态生产部署

同一套 HTML、CSS、JavaScript 和影片素材也可构建为 GitHub Pages 网站：

```bash
python scripts/build_lesson_site.py
python -m http.server 3000 --directory dist/lesson
```

`Deploy geometry lesson` 工作流会将 `dist/lesson` 发布到 GitHub Pages。静态部署使用 `health.json` 作为健康检查文件；Python 应用则使用 `/health`。素材 URL 均为相对路径，因此网页既能部署在 `/`，也能部署在仓库的 `/Math-To-Manim/` 路径前缀下。画布使用本地 JavaScript，不依赖 CDN；支持通过键盘控制尺寸滑块，并会在用户启用减少动态效果偏好时关闭自动动画。
