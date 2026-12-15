# SenseNova Skills Biweekly Report

👋 Welcome to SenseNova Skills, an open-source library purpose-built for office automation and workplace efficiency. It currently covers core scenarios including data visualization(Infographics), presentation generation, Excel data analysis, and multi-source deep research. Designed with high compatibility, the project seamlessly integrates into major Agent frameworks, aiming to unlock the true productivity value of AI in office environments through engineered skill extensions.

⏰ The SenseNova Skills Bi-weekly regularly recaps the latest project iterations and community updates, keeping developers and users fully up-to-speed with our technical roadmap.

> 💡 Note: Bi-weekly updates are listed in reverse chronological order.
---

## 2026.11.2-12.13

### Image Studio: From Style Reference to Finished Image

`sn-image-studio` is a browser-based workspace for text-to-image generation and image editing. Start with a curated example, describe what you want to change in plain language, then choose whether to generate a prompt for review or use it to create an image.

- **Start with a visual reference**: Explore more than 60 style examples, including paper-cut art, collage, illustration, portraits, and posters. Pick a direction without having to write a prompt from scratch.

- **Make changes in plain language**: For example, choose a paper-cut style and ask: “Make this a Guilin landscape, but keep the original headline.” Review the rewritten prompt before generating an image.

- **Create from text or edit an image**: Generate a new image from a description, or upload a photo, product shot, or sketch to edit. You can also choose an aspect ratio.

- **Review and reuse your work**: Preview and compare results, download finished images, and save prompts and examples for future projects.

Image Studio is for community members exploring visual directions, making posters, or developing an existing image further.

### Image to Layers: Make a Finished Image Editable

`sn-image-to-layers` is for situations where you have a poster, screenshot, or single-page design, but no source file. Upload the image, and the tool attempts to separate elements such as the background, text, shapes, and main subject into layers. You can adjust those layers in a browser-based editor, then export the result as image assets or a PPTX file.

- **Separate visual elements**: Organize detected text, shapes, and images into layers that you can move, hide, or reorder.

- **Fill in covered areas**: When you move a foreground element, the tool attempts to reconstruct the background behind it to reduce visible gaps.

- **Adjust the layout**: Change positions, sizes, and text styling in the editor, and compare your edits with the original image.

- **Export for further editing**: Download the layers as assets or export a PPTX file. Text and shapes are kept editable where possible. Results depend on the complexity of the source image, so check the exported file before using it.

Image to Layers is for people updating an old poster, repurposing existing artwork, or bringing a single-page design into a presentation for further editing.

---

## 2026.9.27-11.1

### PPT Creation Workflow Improvements

#### `sn-ppt-*`: From story development to finished visuals

The `sn-ppt-*` suite has been rebuilt around a clear separation between story development and visual production. It now uses a shared, editable outline.md as the source of truth, so every PPT output format is built on the same content foundation.

At the entry point, users can choose the research depth, output format, and design intensity. Depending on those choices, the system can gather supporting material and shape the narrative before turning the same outline into a static deck, an animated presentation, or a creative visual deck. This reduces duplicated research and content drift, making the path from an initial idea to a finished deck more predictable and consistent.

Key benefits:
- One shared narrative: `sn-ppt-story` defines the page count, sequence, titles, key takeaways, and on-slide content limits. The downstream outputs focus on presentation and visual execution.
- Flexible generation depth: Choose between a quick concept draft, targeted research, or a full deep-research workflow based on the time available and the complexity of the topic.
- Multiple presentation formats: Generate static HTML decks, browser-based animated presentations, or full-page visual slides for briefings, launches, explainers, courses, and creative pitches.
- More reliable delivery: The static workflow now separates asset gathering, slide production, and full-deck review, with style constraints, render checks, and content validation built into the process.
- A smoother editing workflow: The upgraded Workbench supports start, status, stop, and resume flows, making it easier to preview and continue working on a deck. The diagnostic tool now reports issues without changing the user’s environment.
  
Three output modes:
- `sn-ppt-standard`: Produces static HTML slides, a presentation page, speaker notes, and a PPTX file. Best suited to formal briefings, sales and fundraising materials, and information-heavy presentations.
- `sn-ppt-dazzle`: Produces a single-file, browser-based animated presentation with animated backgrounds, page entrances, and transitions. Designed for launches, explainers, classroom content, and other presentation-led experiences.
- `sn-ppt-creative`: Produces full-page PNG visuals, with optional PPTX output. A good fit for brand concepts, creative pitches, and content where visual impact is central.
  
The workflow has already been used for a mountain retreat lodging pitch, a joint esports and AI hardware fundraising deck, a black-hole explainer, and an elementary-school solar-system lesson.

### Code2Video: Generate videos directly from code

#### `sn-code-video`: Turn ideas into editable videos with code

`sn-code-video` turns ideas, scripts, and educational content into playable, editable animated videos. It covers the full process from breaking down the brief and planning scenes to sound design, voiceover, frame-by-frame rendering, and final checks. It can be used for explainers, product videos, motion graphics, 3D scenes, music videos, and other creative productions.

Describe what you want to communicate, the visual direction, and the video requirements. The system can then break down the script, design the shots, build the animation, and render the final piece while preserving the source code and validation records. The result is ready to watch, easy to revise, and reusable for future versions.

Key benefits: 
- A broad range of creative uses: Includes eight focused production guides covering knowledge visualization, stylized visuals, character motion, physics simulations, 3D scenes, beat-synced music, and more.
- Frame-level control: Code controls text, graphics, data, camera movement, and motion timing. Deterministic frame-by-frame rendering makes results easier to reproduce and refine.
- Sound and picture stay in sync: Programmatic music, sound effects, and voiceover can share the same event timeline as the visuals, making it easier to keep the edit in sync.
- Built-in delivery checks: Keyframes, thumbnail overviews, and full playback reviews are used to verify dimensions, frame rate, duration, encoding, and audio settings.
- Editable and reusable by design: The source code and commands needed to reproduce the render are preserved, so you can revise the copy, visual style, pacing, and shots without starting over.
  
Each production can be delivered with an MP4 file, editable source code, and validation records, making the workflow suitable for projects that need iteration, reproducibility, and long-term reuse.

💡 Now available on ClawHub: [sn-code-video](https://clawhub.ai/sensenova-skills/skills/sn-code-video).

---

## 2026.8.10-9.13

### Deep Research

#### sn-deepreseach-cli: Upgraded Deep Research CLI

Deep Research has evolved into an independent CLI tool (sn-deepreseach-cli). Instead of relying solely on prompts, the new system orchestrates the entire workflow—from problem decomposition and concurrent search to synthesis, drafting, and verification—while seamlessly connecting to custom Agents or Harnesses.

Key Advantages:
- **More Reliable Workflows**: Standardized steps reduce model hallucination and process drift.
- **Faster Execution**: Multi-source concurrent searching drastically reduces wait times.
- **Trackable Progress**: Real-time progress visualization with resume capability on interruption.
- **Flexible Customization**: Switch base agents, adjust research depth, and customize workflows on demand.
- **Versatile Deliverables**: Generate executive summaries or full reports, exportable in Markdown, PDF, Word, and HTML.

Simply input a topic to receive a well-structured report complete with citations, ideal for competitive analysis, tech research, and industry insights.

### Immersive Web Stories

#### motion-html: Storytelling Through Scroll Animations

motion-html transforms brands, products, or topics into seamless visual narratives. As users scroll, the camera glides smoothly through a continuous spatial canvas, delivering an immersive storytelling experience.

Key Highlights: 
- **Versatile Applications**: Perfect for brand stories, product launches, timelines, interactive features, and virtual showcases.
- **End-to-End Assistance**: Helps structure narratives, plan scenes, unify visual styles, and generate image/video assets.
- **Scroll-Driven Interaction**: Binds text and visual elements directly to scroll gestures for natural scene transitions.

### Team Agent Collaboration Framework

#### TeamHarness: Bringing AI Agents onto the Team

TeamHarness is a human-AI collaboration framework designed for shared context, seamless teamwork, and knowledge retention. It expands single-agent chat into a complete lifecycle: Task Assignment → Execution → Collaborative Review → Knowledge Asset Saving.

Key Advantages: 
- **Seamless Context Sharing**: Automatically links discussion history and files, eliminating repetitive background explanations.
- **Agent Agnostic**: Plugs into Codex, Hermes, OpenClaw, Claude Code, and other agents without altering existing workflows.
- **Local Tool Integration**: Authorizes agents to access local files and dev tools to handle research, coding, writing, and reviewing.
- **Full Visibility & Resumption**: Live dashboards track task progress and blockers; deliverables are saved independently with resume-on-interruption support.

### Image Generation

#### Supported SenseNova-U1.5-Lite

### Proactive Project Agent

#### sn-proactive-agent: Smart Assistant with Long-Term Memory

sn-proactive-agent solves the long-standing issue of AI context loss in ongoing projects. It automatically captures goals, completed milestones, and next steps during daily interactions, creating a closed loop of "Remember → Suggest → Execute → Update."

Key Highlights:
- **Automated Context Capture**: Quietly maintains a complete project snapshot, offering centralized views of progress, to-dos, and daily auto-summarized briefings.
- **Proactive Nudges**: Highlights reusable templates, pending updates, or unblocked tasks via workspace notifications for one-click action.
- **Built for Long-Term Work**: Ideal for multi-stage research, document reuse, and restarting paused initiatives.
- **Unified Cross-Tool Memory**: Integrates across major AI tools to maintain a single, consistent project state.


---

## 2026.7.27 - 8.9

### Deep Research

Actively in development 🧑‍💻👩‍💻

### PPT

#### PPT Skill v2: Rebuilt Unified Generation Pipeline

Over the past two weeks we shipped a milestone release of PPT Skill v2. Rather than bolting another mode onto the existing flow, we rebuilt the pipeline end to end — from understanding the request and parsing materials, through research and narrative structuring, to page generation and delivery — and got both core routes, Static HTML and Dynamic HTML, working end to end. It's now open for anyone to use: 

- **Unified entry point**: Every request enters through `sn-ppt-entry` and flows through `material understanding → optional research (targeted search for Standard, full Deep Research for Deep) → a shared Story (outline.md, readable and editable) → Static or Dynamic HTML generation`. Depth, output format, and design richness are three independent choices — the system can recommend defaults, or you can override any of them. 
- **Static HTML**: Keeps the effect baseline we've tuned across a large set of samples — per-page generation with visual self-checks and full review passes — and now ships both a full-fidelity HTML deck and a PPTX-compatible export by default. The HTML-to-PPTX converter got stronger at handling tables, charts, and complex backgrounds; a failed conversion never affects the HTML deck that's already generated. 
- **Dynamic HTML**: Now handled by `sn-ppt-dazzle`, building on the shared Story to produce a single-file presentation with navigation, transitions, animated backgrounds, and interactive effects — still backed by `CSS, SVG, Canvas, ECharts, Shader, and Three.js`.
- **Task handling and tooling**: Task artifacts now land in a fixed, predictable directory, and interrupted runs resume from where they left off instead of starting over. Search and image generation prefer the native tools of the Agent you're running, falling back to the bundled tools only when those aren't available. 
- **Workbench**: Added full editing support for Dynamic HTML decks, plus fixes for a batch of rough edges — drag-and-drop editing, in-place text editing, and page-flip flicker. The progress page now reflects real task state instead of marking partial completion as done. 
Going forward, we'll keep collecting real-world generations to sharpen visual quality, long-task feedback, Dynamic HTML compatibility, and HTML-to-PPTX fidelity, and to fully connect Workbench with the new generation pipeline.

### Image Generation

Actively in development 🧑‍💻👩‍💻

---

## 2026.7.6 - 7.26

### Deep Research

#### Real-Time Task-Flow Tracking on the Web

Task progress can now be tracked live in the browser across both Normal and Heavy modes, with every execution stage and intermediate artifact surfaced end to end.

#### Rebuilt Task Execution Pipeline

The pipeline is now more flexible: previously fetched material can be reused (all cached under source_cache/), and the report's output format can be chosen dynamically to fit the task at hand.

#### Multilingual Consistency Fix

Skill invocation logic has been refined so that the working language stays aligned with the user's system settings or input language, eliminating mixed-language output.

### PPT

#### PPT Workbench

The new Workbench delivers a one-stop, closed loop from generation to editing:

- **Live generation and preview**: A new task-progress page lets you view slides and JSON artifacts as they are generated. It intelligently follows the latest progress by default and, once finished, transitions seamlessly into the editor.
- **Precise visual editing**: An upgraded three-pane layout supports free drag-and-drop and modification of elements, and lets you select a specific on-slide element to submit to the AI for targeted revision, preventing accidental edits to the rest of the page.
- **Presenting, exporting, and troubleshooting**: Supports full-screen immersive playback and PPTX / PDF / image export, with a built-in file panel for directly diagnosing missing images or path errors.
- **Experience and performance optimizations**: Fixed rendering-size and image-display anomalies, provided a prebuilt Runtime (ready out of the box, no dependency configuration required), and optimized the portrait-mode layout and input-box experience.

### Image Generation

#### [Issue #109](https://github.com/OpenSenseNova/SenseNova-Skills/issues/109) fixed: Enhanced Error Messaging for Image-Generation Failures

For Gemini / Nano Banana image-generation failures, precise error-cause messages were added to speed up troubleshooting.

---

## 2026.6.22 - 7.5

### Deep Research 

**Now supports three modes: `quick/normal/heavy`**

Deep Research now supports three modes — `quick/normal/heavy`. You can specify a mode explicitly, or let the model recommend one based on the complexity of the question, the evidence required, and the goal of the report. The three modes differ as follows:

| **Mode** | **Estimated time**  | **Best for**                                                                                                                              | **Output characteristics**                                                                                                                                                            | **Examples**                                                                                                                                                  |
|----------|---------------------|-------------------------------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------|
| quick    | ~10 minutes         | Simple fact-checking, single questions, single-dimension lookups                                                                          | Delivers a reliable answer quickly; typically relies on a few authoritative sources without full multi-source cross-validation                                                        | When does a certain policy take effect? Who is the current CEO of a given company?                                                                            |
| normal   | ~30 minutes         | Industry overviews, competitor comparisons, policy interpretation, trend analysis, and other questions that need fairly complete coverage | Breaks the topic into multiple research dimensions, performs multi-source evidence gathering, verification, and structured writing to produce a report with fairly complete coverage  | Analyze the current state of the home-robotics supply chain; compare the capabilities and positioning of three AI office products                             |
| heavy    | ~60 minutes or more | Highly complex, high-stakes, or deep-dive questions such as strategic research, investment due diligence, and complex causal analysis     | Builds on normal with additional rounds of research, multi-perspective review, targeted follow-up research, and section-by-section writing to produce a more in-depth research report | Assess whether now is the right time to enter the embodied-intelligence space; conduct full market and competitive due diligence for a new business direction |

> 👀 TIPS:
> - If you are unsure which mode to choose, simply describe your research goal and let the model recommend one;
> - Choose quick when you are short on time or only need to verify a single fact, normal when you need a complete report, and heavy when you need in-depth due diligence or strategic judgment.

### PPT

We are rolling out a more comprehensive update to PPT generation. Stay tuned.

### Image Generation

Related features are currently being updated.



## 2026.6.8 – 6.21 

### Deep Research

**1. Deep Research**
We have rebuilt Deep Research. It now runs each investigation through a complete five-step flow: understand the request → draft a research plan → gather evidence across multiple dimensions → synthesize → generate the report. Intermediate results from every step are saved along the way, so an interrupted run can resume instead of starting over.

For evidence gathering, we connected more specialized data sources for each dimension. This release adds three new source types to make results more authentic and reliable:

- China market: covers the Chinese market, macroeconomics, regulatory policy, public tenders, and listed-company disclosures
- Annual reports: covers corporate annual and periodic reports
- Social media: covers public trending topics, encyclopedia trends, and the developer ecosystem

We also significantly expanded academic search, integrating sources such as arXiv, Crossref, OpenAlex, Google Scholar, and Semantic Scholar, with support for following citation chains.

The system retains the evidence and sources behind each investigation and cross-checks them, producing results that can be traced and verified. This keeps user-facing reports comprehensive and well-grounded, reduces AI hallucination, and makes them ready for real-world use.

> Note: explicit citation numbering in the report body is still being refined; in the current version, source information is mainly preserved within the research results.

**2. Other Functions Update**
- Full-version research is now live: reports are more comprehensive, with traceable sources for cited content. A faster quick mode will follow to shorten generation time.
- Upgraded HTML report rendering: For data analysis and deep research, the HTML styling has been upgraded for better visualization.

Going forward, we will keep optimizing Deep Research generation speed to further improve the experience.

### PPT
- Fast Mode Demo: Launched Fast Mode: users can choose between a quick preview of partial results or full generation. After generating a PPT in fast mode, the system also offers revision suggestions to help produce content faster and more accurately.
- Combined standard mode with infographics: when a generated page involves flowcharts or infographics, the system calls the SenseNova U1 model to generate the image, yielding better results than the previous SVG-assembled infographics.

We will add more templates and reference cases to further improve generation quality.

