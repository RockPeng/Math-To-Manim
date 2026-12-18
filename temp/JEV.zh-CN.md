# 评审模式

默认情况下，Jev 仅提供建议：每个检查点评估一次，不会因分数触发重新生成、额外调查或自动重试。若 Jev 无法响应，系统会记录此情况，不会据此推断其已批准。下方的严格门禁契约仅适用于 `--review-mode gated`。

若要在不再产生额外费用的情况下完成已保存的场景，`render-existing` 不会进行任何模型/API 调用，并会将输出标记为 `not_reviewed`。此前的评审结果保持不变。本地渲染完成不代表 Jev 已批准。

# TypeSafe Jev 判定契约

Jev 是 TypeSafe 单独提供的 System One 模型，版本为 **jev-1.13.0**，通过 **typesafe-sdk 0.7.5** 和 `TYPESAFE_API_KEY` 调用。它不是 Astra 的一种 persona。此前 Sol 评审器代码错误地使用了“jev”这个名称；现在该代码命名为 `src/sol/astra_reviewer.py`，并通过显式选项 `--evaluator astra_review` 使用。历史评审产物保留其原始记录；它们不属于 TypeSafe 评估。正式实现以 `src/astra/jev.py` 为准。

在 brief、mathematics、storyboard、scene 和 render 的每个检查点：

1. Astra 在一个全新的 Codex SDK 会话中，审查确切的候选产物及相关上游产物。渲染审查器还会收到抽样帧图像。
2. 执行框架会验证证据引用是否精确，并检查 SHA-256 哈希。
3. Jev 会收到文本产物、Astra 审查结果、检查点和原始请求。图像仅以明确标注来源的 Astra 观察结果来表示。
4. 两个原子化的 Score 问题会评估检查点专属证据。每项在 0–4 分制下都必须至少得 3.2 分，置信度至少为 0.65。
5. Noul 的证据充分性必须至少为 0.8；Noul 对阻断性缺陷的判定概率必须不高于 0.2。若 Astra 留有尚未解决的阻断项，也会被拒绝。
6. Choice 会选择修复角色。置信度低于 0.65 时，会将任务路由回当前阶段以收集更多证据。路由不会跳过尚未获批的前序阶段。

这些阈值是暂定的工程策略，并非经过校准的准确率。Jev 的置信度反映答案分布，不构成正确性的证明。人工校准应对留出的已接受和已拒绝产物进行标注，按阶段衡量误接受率和误拒绝率，然后对任何策略变更进行版本管理。抽样帧无法验证运动的每一刻。Jev 看不到像素。

## 身份验证与失败处理

将 `TYPESAFE_API_KEY=your-key` 保存到仓库中受 Git 忽略的 `.env.local` 文件，或通过进程环境变量提供。该本地文件会直接读入 TypeSafe 客户端，绝不会传给 Astra 或渲染器。Codex 使用独立的缓存 ChatGPT 登录状态。凭据绝不会写入运行产物。

缺少密钥、API 调用失败、响应格式错误或修复预算耗尽都会使运行停止。实时 Jev 门禁不会使用模拟结果或 Astra 作为后备。

## 审计记录

每次尝试都会保存 Astra 审查结果、确切输入的哈希、TypeSafe 请求状态、原始类型化响应和确定性的门禁判定。由 Astra 审查结果推导的反馈会明确标注；这些文字不是 Jev 生成的。获批阶段会绑定原始请求及所有上游产物的哈希。产物或评估策略一旦变更，缓存的审批即失效。恢复运行时会重新渲染并重新检查影片。离线测试使用显式替身，不能作为实时证据。

[TypeSafe 简介](https://docs.typesafe.ai/introduction) ·
[Python SDK](https://docs.typesafe.ai/sdk/python) ·
[置信度](https://docs.typesafe.ai/confidence)

## Jev 选定的调查

Jev 不会执行工具，也不会以文字生成建议。CLI 会通过 Choice 问题提供一个经允许列表限定的操作菜单。宿主程序会通过一个专门的 Astra 会话执行所选操作；该会话会使用工具，并撰写有具体证据支持的建议。其文字会标明由 Astra 提供。

| 操作 | 调查内容 |
|---|---|
| `check_math` | 计算公式、检查定义域与拓扑，并查阅一手参考资料 |
| `clarify_definitions` | 定位术语首次出现之处，提出定义和精确的教学顺序 |
| `inspect_scene` | 检查源码及已安装的 Manim API，并建议具体修正 |
| `inspect_frames` | 检查实际帧，并按文件名指出可见问题 |
| `replan_camera` | 建议摄像机目标、缩放、标签、颜色和停留时长 |
| `no_action` | 不进行额外调查 |

操作会按检查点筛选。置信度低于 0.65 时不会派发工具。被拒绝的门禁可以在常规且有界的修复循环继续前请求一次调查。调查不能推翻被拒绝的门禁，也不会编辑候选产物。修复后的候选产物必须通过新一轮审查和 Jev 门禁。

```bash
math-to-manim recommend runs/astra/<run-id> --stage storyboard --attempt 3
math-to-manim recommend runs/astra/<run-id> --stage storyboard --attempt 3 --execute
```

第一条命令会记录 Jev 的选择；若置信度足够，`--execute` 会执行该操作。独立报告仍仅供参考，不会更改当前运行的审批状态。请求、响应、操作概率、证据哈希和调查报告会保存在 `recommendations/` 下（由门禁触发的操作则保存在 `attempts/` 下）。这是由宿主程序派发的工具路由，并非 Jev 原生的函数调用。

[TypeSafe：Jev 与编码代理](https://docs.typesafe.ai/introduction/coding-agents)

关于全部 16 项评分标准、证据要求、修复操作和验证准则，请参阅[详细的艺术性决策图](JEV_DESIGN_MAP.md)。

若选定的调查提供了新证据，门禁可以针对扩展后的状态再评估一次。两次判定都会保留。这并非对未变化证据反复抽样；原始审查中尚未解决的阻断项仍会阻止批准。

每次新的 SDK 调用还会写入一份 `.http.json` 回执，其中包含实际请求 URL、UTC 时间、HTTP 状态、请求体哈希和选定的非机密响应头。重试过程会如实保留记录。空回执不代表 API 调用成功。授权请求头和密钥会被排除。
