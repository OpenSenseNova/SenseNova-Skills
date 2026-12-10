# 图片分层

[English](sn-image-to-layers.md) | 简体中文

`sn-image-to-layers` 将一张海报、截图或单页设计拆解为独立图层素材和合成预览，支持遮挡内容重建、执行已有图层计划，以及本地交互编辑。主要交付物是图层素材与预览；用户需要时，再交付可编辑 PPTX。

完整执行规则见 [skill 说明](../skills/sn-image-to-layers/SKILL.md)和[图层规划参考](../skills/sn-image-to-layers/references/planning.md)。

## 环境要求与模型配置

- Python 3.10+、Node.js 22+，且 npm 在 `PATH` 中可用。
- 可写的运行时缓存目录；首次安装依赖需要联网。
- 宿主 Agent 能查看源图、规划图层、写入文件并执行本地命令。
- 宿主图片编辑工具能接收参考图，保存 PNG 并保留前景透明通道，且输出比例能匹配参考图或显式指定。仅有文生图能力不够；缺少上述能力时应在规划前停止，不应静默切换到其他流程。

该 skill 不依赖 `sn-image-base`，不另行调用独立配置的模型 API，也不读取 `SN_IMAGE_GEN_*` 来选择模型或认证。图层规划由当前 Agent 完成，像素重建由其自身图片编辑工具完成。宿主工具的认证、配额、费用和数据处理规则仍然适用，不能据此认为整个流程免费或完全离线。

## 安装与检查

按仓库[安装指南](../INSTALL_CN.md)将 skill 加载到 Agent。以下命令在仓库根目录、macOS/Linux shell 中执行；若已复制到 Agent 的技能目录，请改用该目录中 `scripts/host.py` 的绝对路径。原生 Windows 使用 `python` 替代 `python3`。

```bash
python3 skills/sn-image-to-layers/scripts/host.py doctor
```

`doctor` 检查 Python、Node.js、npm、缓存可写性和依赖就绪状态，不安装软件包。非零退出码表示有前置条件缺失；若缺少依赖，安装后再检查：

```bash
python3 skills/sn-image-to-layers/scripts/host.py setup
python3 skills/sn-image-to-layers/scripts/host.py doctor
```

安装通过 npm 和 pip 在独立缓存中完成，不修改 skill 源码目录。默认缓存为 `~/.cache/sn-image-to-layers`，可通过 `LAYER_SKILL_CACHE` 指定其他可写目录。安装与运行应保持缓存配置和 Python 环境一致。离线使用需提前准备与当前平台、Python 匹配的缓存，宿主工具也必须能在相应环境下工作。

`doctor` 通过不代表宿主模型认证、图片编辑能力或完整分层流程已验证。

## 在 Agent 中调用

附上源图，并说明后续需要编辑哪些部分：

> 使用 sn-image-to-layers，将这张海报拆成背景、标题、正文和插画图层。保持原有布局，交付图层素材与合成预览，并说明无法可靠识别的文字或无法可靠重建的遮挡内容。

如果需要演示文稿，可补充：

> 同时提供可编辑 PPTX，并说明哪些元素仍是图片，而不是原生可编辑的文字或形状。

Agent 应先查看源图、检查环境与图片编辑工具，再依据规划参考生成 `layer-plan-v15` 计划。可选路线包括本地文字、几何、背景渲染及直接提取，Agent 编写 SVG，以及宿主图片编辑工具执行像素重建。单独运行终端命令不会自动完成宿主任务。

## 工作流程与产物

以下步骤由 Agent 执行，输入使用绝对路径，每份计划使用新的任务目录：

| 阶段 | 命令 / 职责 |
| --- | --- |
| 阅读规划规则 | `host.py plan-prompt` 输出内置参考，无需安装依赖。 |
| 准备 | `host.py prepare --input SOURCE --plan PLAN --run NEW_DIRECTORY` 验证计划并裁出参考图，不执行图层渲染。 |
| 本地渲染 | `host.py render-local --run RUN_DIRECTORY` 渲染脚本路线的图层。 |
| 完成宿主任务 | Agent 编写 SVG 或调用自身图片编辑工具，再按图层 ID 将完成的素材记录到批量 JSON 文件。 |
| 导入 | `host.py import --run RUN_DIRECTORY --batch RUN_DIRECTORY/assets.json` 验证并导入宿主素材；素材相对路径以批量文件所在目录为基准。 |
| 合成导出 | `host.py finish --run RUN_DIRECTORY` 合成图层并写入 `result.json`；先等待本地渲染和导入完成。 |
| 视觉核对 | 交付前对照源图与预览，检查文字、位置、层级、遮挡和透明边缘。 |

表中的 `host.py` 均需通过 Python 调用，脚本路径参见安装章节。任务目录中保留 `source.png`、`plan.json`、参考裁图、导入素材、本地渲染、导出文件和执行记录。实际产物路径以 `result.json` 为准，不应猜测文件名，也不能把导出成功等同于视觉核对完成。

可编辑图层不等于每个像素都还原成原生矢量或文字对象。生成和提取的图层仍是栅格素材，导出保真度受源图、重建路线、字体和支持特性影响。应说明无法识别的文字和实际观察到的差异，不承诺精确恢复原始设计文件。

## 继续执行与交互编辑

使用 `host.py tasks --run RUN_DIRECTORY` 查看尚未完成的宿主素材。若 `finish` 返回 `awaiting_host_assets` 且退出码为 `2`，完成并导入列出的素材后再执行 `finish`；这表示仍有工作待完成，不是已成功导出。

替换素材时，只重新导入需要修正的图层，再运行 `finish`，因为导入会使之前的 `result.json` 失效。计划变更则使用新的任务目录。给长耗时命令足够时间，不要在同一任务上重复启动渲染或导出进程。

成功执行 `finish` 后，运行 `host.py editor --run RUN_DIRECTORY`。编辑器监听 `127.0.0.1`，默认选择可用端口；收到 `editor_ready` 且 `verification.status=passed` 后再使用返回的地址。远程宿主需提供相应的端口访问方式。这是独立的图层编辑器，不是 Image Studio 或 PPT 工作台。
