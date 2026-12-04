# Image to Layers

English | [简体中文](sn-image-to-layers_cn.md)

`sn-image-to-layers` decomposes one poster, screenshot, or single-page design into separate layer assets and a composite preview. It can reconstruct occluded content, execute an existing layer plan, and provide a local editing interface. Deliver an editable PPTX when requested; layer assets and the preview are the primary deliverables.

See the [skill contract](../skills/sn-image-to-layers/SKILL.md) and [planning reference](../skills/sn-image-to-layers/references/planning.md) for the full execution rules.

## Requirements and Model Configuration

- Python 3.10+, Node.js 22+, and npm on `PATH`.
- A writable runtime cache and network access for the initial dependency installation.
- A host Agent that can inspect the source image, plan layers, write files, and run local commands.
- A host image editing tool that accepts reference images, saves PNG output with transparency for foreground layers, and matches or explicitly controls the reference proportions. Text-to-image alone is not sufficient. If these capabilities are missing, stop before planning rather than silently substituting another workflow.

The skill does not use `sn-image-base`, call a separately configured model API, or read `SN_IMAGE_GEN_*` to choose its model or credentials. The current Agent plans the layers and uses its own image editing tool for reconstruction. Authentication, quotas, costs, and data handling for those host tools still apply; this is not a guarantee of free or entirely offline processing.

## Install and Check

Load the skill into your Agent using the repository [installation guide](../INSTALL.md). The commands below assume the repository root and a macOS/Linux shell; for a copied skill, use the absolute path to its `scripts/host.py`. On native Windows, use `python` instead of `python3`.

```bash
python3 skills/sn-image-to-layers/scripts/host.py doctor
```

`doctor` checks Python, Node.js, npm, cache writability, and dependency readiness without installing packages. A nonzero exit means a prerequisite is missing. If dependencies are missing, install them and check again:

```bash
python3 skills/sn-image-to-layers/scripts/host.py setup
python3 skills/sn-image-to-layers/scripts/host.py doctor
```

Setup uses npm and pip in a separate cache, leaving the skill source directory unchanged. The default cache is `~/.cache/sn-image-to-layers`; optionally set `LAYER_SKILL_CACHE` to another writable directory. Keep the cache setting and Python environment consistent between installation and execution. Offline use requires a prepared cache matching the current platform and Python, plus host tools that can operate in that environment.

Passing `doctor` does not verify the host's model authentication, image editing capabilities, or a complete decomposition.

## Ask the Agent

Attach the source image and describe what you need to edit:

> Use sn-image-to-layers to split this poster into background, title, body text, and illustration layers. Keep the original layout, provide the layer assets and composite preview, and identify any text or occluded content you cannot reconstruct reliably.

For a presentation, add:

> Also provide an editable PPTX and explain which elements remain images rather than native editable text or shapes.

The Agent should inspect the source, check the environment and image tool, then create a `layer-plan-v15` plan using the planning reference. Available routes include local text, geometry, background rendering, and direct extraction; Agent-written SVG; and host image editing for pixel reconstruction. A terminal command alone does not perform the host jobs.

## Workflow and Outputs

The Agent runs these stages, using absolute paths for inputs and a new task directory for each plan:

| Stage | Command / responsibility |
| --- | --- |
| Read planning rules | `host.py plan-prompt` prints the bundled reference without installing dependencies. |
| Prepare | `host.py prepare --input SOURCE --plan PLAN --run NEW_DIRECTORY` validates the plan and creates reference crops; it does not render layers. |
| Render local layers | `host.py render-local --run RUN_DIRECTORY` renders the script routes. |
| Complete host jobs | The Agent writes SVG or invokes its image editing tool, then records completed assets by layer ID in a batch JSON file. |
| Import | `host.py import --run RUN_DIRECTORY --batch RUN_DIRECTORY/assets.json` validates and imports host assets. Relative asset paths resolve from the batch file. |
| Finish | `host.py finish --run RUN_DIRECTORY` composites the layers and writes `result.json`. Wait for local rendering and imports to finish first. |
| Review | Compare the source and preview for text, positions, stacking, occlusions, and transparent edges before delivery. |

In the table, invoke `host.py` through Python using the script path from the installation section. The task directory contains `source.png`, `plan.json`, reference crops, imported assets, local renders, exports, and receipts. Read actual product paths from `result.json`; do not infer filenames or treat a successful export as a completed visual review.

Editable layers do not mean every pixel becomes a native vector or text object. Generated and extracted layers remain raster assets, and export fidelity depends on the source, reconstruction route, fonts, and supported features. Report unreadable text and observed differences rather than promising an exact recovery of the original design file.

## Resume and Edit

Use `host.py tasks --run RUN_DIRECTORY` to list outstanding host assets. If `finish` returns `awaiting_host_assets` with exit code `2`, complete and import those assets, then rerun `finish`; this is a pending-work state, not a completed export.

Re-import only the layers that need replacement and rerun `finish`, because importing invalidates the previous `result.json`. If the plan changes, start a new task directory. Allow long-running commands to finish and avoid duplicate render or export processes on the same task.

After a successful `finish`, run `host.py editor --run RUN_DIRECTORY`. The editor binds to `127.0.0.1` and selects an available port by default; use the returned address only after `editor_ready` reports `verification.status=passed`. Remote hosts need an appropriate port-access mechanism. This editor is separate from Image Studio and the PPT workbench.
