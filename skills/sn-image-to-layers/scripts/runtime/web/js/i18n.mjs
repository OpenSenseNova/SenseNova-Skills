// Editor UI language: follows the host/browser language, can be forced with ?lang=zh or ?lang=en,
// and remembers the user's explicit choice per browser. English is the source text in the markup and code.
const STORAGE = 'layer-editor-lang';
const forced = new URLSearchParams(location.search).get('lang');
const remembered = (() => { try { return localStorage.getItem(STORAGE); } catch { return null; } })();

function detect() {
  if (forced === 'zh' || forced === 'en') return forced;
  if (remembered === 'zh' || remembered === 'en') return remembered;
  const tags = navigator.languages?.length ? navigator.languages : [navigator.language || ''];
  return tags.some(tag => /^zh\b/i.test(tag)) ? 'zh' : 'en';
}

let current = detect();
export const lang = () => current;

export function setLang(next) {
  current = next === 'zh' ? 'zh' : 'en';
  try { localStorage.setItem(STORAGE, current); } catch {}
  location.reload();
}

// English → Chinese. Parameterised entries use {name} placeholders shared by both languages.
const MESSAGES = [
  ['Layer editor · Image Layers', '图层编辑器 · Image Layers'],
  ['Layer editor', '图层编辑器'],
  ['Previous', '上一张'],
  ['Next', '下一张'],
  ['Saved', '已保存'],
  ['Save changes for all images (⌘ / Ctrl S)', '保存全部图片的修改（⌘ / Ctrl S）'],
  ['Effects export', '特效导出'],
  ['Textures to image only', '仅纹理转图片'],
  ['Prefer native editable', '优先原生可编辑'],
  ['Effects faithful (text and shapes)', '特效保真（文字与图形）'],
  ['Download the source material PNGs and the layer manifest', '下载当前结果的原始材质 PNG 和图层对应清单'],
  ['Download textures', '下载纹理素材'],
  ['Export saved edits, one page per image', '导出已保存的编辑结果，每张图片一页'],
  ['Export PPTX', '导出 PPTX'],
  ['Layers', '图层'],
  ['Source reference', '原图参考'],
  ['Source reference overlay', '原图参考叠层'],
  ['View source ↗', '查看原图 ↗'],
  ['Search layers or text…', '搜索图层或文字…'],
  ['Search elements', '搜索元素'],
  ['Filter layer types', '筛选图层类型'],
  ['All', '全部'],
  ['Text', '文字'],
  ['Shape', '形状'],
  ['Image', '图片'],
  ['Background', '背景'],
  ['Layer list', '图层列表'],
  ['Layers are listed top to bottom. Click the eye to hide an element; lock it to avoid accidental dragging.', '图层从上到下排列。点击眼睛隐藏元素，锁定后可避免误拖。'],
  ['Select / drag (V)', '选择 / 拖动（V）'],
  ['Select tool', '选择工具'],
  ['Select', '选择'],
  ['Pan canvas (H or hold Space)', '平移画布（H 或按住空格）'],
  ['Pan tool', '平移工具'],
  ['Pan', '平移'],
  ['Undo', '撤销'],
  ['Undo (⌘ / Ctrl Z)', '撤销（⌘ / Ctrl Z）'],
  ['Redo', '重做'],
  ['Redo (⌘ / Ctrl Shift Z)', '重做（⌘ / Ctrl Shift Z）'],
  ['Restore position, size, and stacking of unlocked layers; keep text and style edits', '还原未锁定图层的位置、尺寸和叠放顺序；保留文字与样式修改'],
  ['Reset layout', '还原布局'],
  ['Drag the divider to compare the original and the reconstruction', '拖动分隔线对比原图和重建结果'],
  ['Compare source', '原图对比'],
  ['Zoom out', '缩小'],
  ['Zoom in', '放大'],
  ['Back to 100%', '回到 100%'],
  ['Fit the canvas and visible layers', '完整显示画布和可见图层'],
  ['Fit canvas', '适应画布'],
  ['Draggable element canvas', '可拖动元素画布'],
  ['Source comparison canvas', '原图对照画布'],
  ['Compare divider position', '原图对比分隔线位置'],
  ['Loading page…', '正在加载页面…'],
  ['Retry', '重试'],
  ['This source has no editable elements', '这张原图暂无可编辑元素'],
  ['Drag an element or group · Alt-drag a single member · Space + drag to pan · Wheel to pan · ⌘ / Ctrl + wheel to zoom', '拖动元素或组合移动 · Alt 拖动单个成员 · 空格 + 拖动平移 · 滚轮平移 · ⌘ / Ctrl + 滚轮缩放'],
  ['Drag elements to move · Space + drag to pan · Wheel to pan · ⌘ / Ctrl + wheel to zoom', '拖动元素移动 · 空格 + 拖动平移 · 滚轮平移 · ⌘ / Ctrl + 滚轮缩放'],
  ['Source on the left · reconstruction on the right · drag the divider to compare', '左侧原图 · 右侧重建 · 拖动分隔线对比'],
  ['Click an element to start editing', '点击一个元素开始编辑'],
  ['Properties', '属性'],
  ['Canvas preview', '画布预览'],
  ['Canvas background', '画布底色'],
  ['Preview only; does not change layers or the PPTX background', '仅影响预览，不改变图层或 PPTX 背景'],
  ['Checkerboard', '棋盘格'],
  ['White', '白色'],
  ['Dark', '深色'],
  ['Select an element on the canvas', '选中画布上的元素'],
  ['to see its position, size, and recognition info', '查看位置、尺寸与识别信息'],
  ['Element X coordinate', '元素 X 坐标'],
  ['Element Y coordinate', '元素 Y 坐标'],
  ['Element width', '元素宽度'],
  ['Element height', '元素高度'],
  ['Keep proportions when resizing', '调整尺寸时保持比例'],
  ['Layer opacity', '整层不透明度'],
  ['Move above all layers', '移到所有图层上方'],
  ['Bring to front ↑', '置顶 ↑'],
  ['Move below all layers', '移到所有图层下方'],
  ['Send to back ↓', '置底 ↓'],
  ["Restore the selected layer's position, size, content, and style; undoable", '还原所选图层的位置、尺寸、内容和样式；可撤销'],
  ['Reset layer', '还原图层'],
  ['Edit reconstruction source', '编辑重建源码'],
  ['Split, group, and attribution', '拆分、组合与归属'],
  ['Fill pattern', '填充纹样'],
  ['Current tile unit', '当前平铺单元'],
  ['Text content and style', '文字内容与样式'],
  ['Text block', '文本块'],
  ['Choose text block', '选择文本块'],
  ['Font', '字体'],
  ['Text font', '文字字体'],
  ['Size', '字号'],
  ['Text size', '文字字号'],
  ['Weight', '字重'],
  ['Loading', '读取中'],
  ['400 · Regular', '400 · 常规'],
  ['700 · Bold', '700 · 加粗'],
  ['Text color', '文字颜色'],
  ['Text color picker', '文字颜色调色盘'],
  ['Fields show the current value for the selection. Clear an edited field to restore the source style.', '字段显示所选范围的当前值。清空已修改的字段可恢复源样式。'],
  ['Text effects', '文字字效'],
  ['Effects apply to the current text block; click Apply to commit.', '字效作用于当前文本块，点击应用生效。'],
  ['Restore current text block effects', '恢复当前文本块字效'],
  ['Shadow and outer glow are mutually exclusive; an enabled gradient takes precedence over the text color. Decoration lines do not stack with stroke or gradient. Effects keep the original layer bounds, so check the edges.', '阴影与外发光二选一；渐变启用时优先于文字颜色。装饰线不与描边或渐变叠加。字效保留原图层边界，请检查边缘。'],
  ['Shape style', '图形样式'],
  ['Edit scope', '编辑范围'],
  ['Shape edit scope', '图形编辑范围'],
  ['Whole layer', '整个图层'],
  ['Locate preview of the selected shape part', '所选图形部件定位预览'],
  ['Yellow is for locating only and is neither saved nor exported.', '黄色仅用于定位，不保存或导出。'],
  ['Clear selected part overrides', '清除所选部件覆盖'],
  ['Clear all part overrides', '清除全部部件覆盖'],
  ['Fill', '填充'],
  ['Fill color picker', '填充色调色盘'],
  ['Shape fill', '几何填充'],
  ['Stroke', '描边'],
  ['Stroke color picker', '描边色调色盘'],
  ['Shape stroke', '几何描边'],
  ['Stroke width', '线宽'],
  ['Shape stroke width', '几何线宽'],
  ['Current SVG style (read-only)', '当前 SVG 样式（只读）'],
  ['Size and stroke width use SVG local coordinates. A mixed value means the selection contains several styles.', '字号和线宽按 SVG 局部坐标显示。混合值表示选区含多种样式。'],
  ['Layer preview', '图层预览'],
  ['Click Save when you finish editing; switching images keeps unsaved changes within this window.', '编辑完成后点击 Save 保存；切换图片会保留本窗口内的未保存修改。'],
  ['PPTX uses saved edits; hidden layers are excluded. Source viewing and canvas background affect the preview only.', 'PPTX 使用已保存的编辑结果；隐藏层不参与导出。原图查看与画布底色仅影响预览。'],
  ['PPTX exported', 'PPTX 已导出'],
  ['Download export notes', '下载导出说明'],
  ['Locate problem layer', '定位问题图层'],
  // dynamic strings
  ['Saving…', '保存中…'],
  ['Save failed · retry Save', '保存失败 · 请重试 Save'],
  ['● Unsaved', '● 未保存'],
  ['✓ Saved', '✓ 已保存'],
  ['Save your changes first, then export', '请先点击 Save 保存修改，再导出'],
  ['Export the saved edits of all images', '导出全部图片的已保存编辑结果'],
  ['Changes from this Save are saved; later edits are still unsaved', '本次 Save 的修改已保存，后续修改仍未保存'],
  ['Changes saved', '修改已保存'],
  ['Page failed to load · ', '页面加载失败 · '],
  ['Sub-image failed processing or validation', '子图未通过处理或校验'],
  ['Upstream produced no boxes', '上游未产出框'],
  ['This image has no editable layers; view the source or switch images.', '这张图片没有可编辑的图层，可以查看原图或切换其他图片。'],
  ['Loading text fonts…', '正在加载文字字体…'],
  ['Fonts did not load; showing layer previews.', '字体未加载，当前显示图层预览。'],
  ['Exit compare', '退出对比'],
  ['Source', '原图'],
  ['Edit result', '编辑结果'],
  ['No layers match', '没有符合条件的图层'],
  [' · locked', ' · 已锁定'],
  ['Drag the divider to compare source and reconstruction', '拖动分隔线查看原图与重建'],
  ['Comparing with the source.', '当前为原图对比模式。'],
  ['Selected part or group · reading…', '所选部件或分组 · 正在读取…'],
  ['Whole layer · reading…', '整个图层 · 正在读取…'],
  ['Selected part or group · includes parent and part overrides', '所选部件或分组 · 含上级与部件覆盖'],
  ['Whole layer · includes all style overrides', '整个图层 · 含所有样式覆盖'],
  ['Cannot read reliably', '无法可靠读取'],
  ['Failed to read current styles; check the preview or reselect the layer.', '当前样式读取失败，请检查预览或重新选择图层。'],
  ['The group contains a locked layer', '组合中有锁定图层'],
  ['Save current changes first', '请先保存当前修改'],
  ['Layout of unlocked layers restored; undoable', '已还原未锁定图层的布局，可撤销'],
  ['Enter a valid style; colors use #RRGGBB or none', '请输入有效样式；颜色使用 #RRGGBB 或 none'],
  ['PPTX export failed', 'PPTX 导出失败'],
  ['Export failed, please retry.', '导出失败，请重试。'],
  ['Saved edits are kept; adjust and retry.', '已保存的编辑结果仍然保留，可以调整后重试。'],
  ['Exporting…', '导出中…'],
  ['Export service unavailable, please retry.', '导出服务暂不可用，请重试。'],
  ['File downloaded, using saved edits of all images.', '文件已下载，使用全部图片的已保存编辑结果。'],
  ['Text boxes allow wording changes and shapes allow style changes; images only move, resize and change opacity, and text inside images cannot be edited directly.', '文本框可修改文字，形状可修改样式；图片仅支持位置、尺寸和透明度调整，图片内文字不能直接修改。'],
  ['Export notes could not be loaded; the file was downloaded. Check fonts, text edges and shapes in PowerPoint.', '导出说明暂时无法加载，文件已下载；请在 PowerPoint 中检查字体、文字边缘和形状显示。'],
  ['Export did not finish; check that the editing service is still running and retry.', '导出未完成，请检查编辑服务是否仍在运行后重试。'],
  ['Packaging…', '打包中…'],
  ['Texture download failed', '纹理下载失败'],
  ['Textures downloaded; unzip and pick the PNGs in PowerPoint', '纹理素材已下载，解压后可在 PowerPoint 中选择 PNG'],
  ['No editable images', '没有可编辑的图片'],
  ['Cannot open the page · ', '无法打开页面 · '],
  ['Text and style are editable. PPTX will try to export native text; font embedding, effect approximation and partial rasterization follow this export report; this label does not mean export was verified.', '当前可编辑文字与样式。PPTX 将尝试导出原生文字，字体嵌入、效果近似及局部转图以本次导出报告为准；此标签不代表已通过导出验证。'],
  ['Fill, stroke and width are editable; path nodes are not. Parts follow the edit-scope list. Native shapes, partial images and approximation differences follow this export report. A width of 0 means no stroke.', '当前可改填充、描边和线宽，不支持路径节点编辑；内部部件以编辑范围列表为准。PPTX 原生形状、局部图片及近似差异以本次导出报告为准。线宽为 0 表示无描边。'],
  ['Only layer position, size, visibility and opacity can change; internal text and parts cannot. SVG style editing needs the online editor.', '当前仅支持整层位置、尺寸、显隐和不透明度调整，不能改内部文字或部件；SVG 的样式编辑需要在线编辑器。'],
  ['Layer bounds exceed the page; full text is kept. Move it back or adjust the layout.', '图层范围超出页面，完整文字已保留；可移动回页内或调整布局。'],
  ['Inherit source fill', '继承源填充'],
  ['Change only the fill, stroke and width of the selected shape or group; layout still applies to the whole layer. Leave blank to inherit the source style and parent overrides; part overrides win.', '仅改所选形状或组的填充、描边、线宽；布局仍作用于整层。留空继承原样式及上级覆盖，部件覆盖优先。'],
  ['Whole-layer style is still editable; individual shapes or pure shape groups can be selected. Definitions, clipping, masks, reused references and inner path contours are not edited separately.', '整层样式仍可修改；可单独选择形状或纯图形组。定义、裁剪、蒙版、复用引用及路径内部子轮廓不单独编辑。'],
  // inspector
  ['Start color', '起始颜色'],
  ['End color', '终止颜色'],
  ['Linear gradient angle °', '线性渐变角度 °'],
  ['Center X %', '圆心 X %'],
  ['Center Y %', '圆心 Y %'],
  ['Radius (short side %)', '半径（短边 %）'],
  ['Fill opacity', '填充透明度'],
  ['Opacity %', '不透明度 %'],
  ['Stroke color', '描边颜色'],
  ['Stroke width px', '描边宽度 px'],
  ['Stroke opacity %', '描边不透明度 %'],
  ['Stroke order', '描边顺序'],
  ['Below fill', '位于填充下方'],
  ['Above fill', '位于填充上方'],
  ['Shadow / outer glow', '阴影 / 外发光'],
  ['Effect color', '光影颜色'],
  ['Effect opacity %', '光影不透明度 %'],
  ['Horizontal offset px', '水平偏移 px'],
  ['Vertical offset px', '垂直偏移 px'],
  ['Blur radius px', '模糊半径 px'],
  ['Second layer color', '后层颜色'],
  ['Second layer blur px', '后层模糊 px'],
  ['Second layer opacity %', '后层不透明度 %'],
  ['Second layer horizontal offset px', '后层水平偏移 px'],
  ['Second layer vertical offset px', '后层垂直偏移 px'],
  ['Glyph gradient', '字面渐变'],
  ['Decoration lines', '装饰线'],
  ['Underline', '下划线'],
  ['Line-through', '删除线'],
  ['Overline', '上划线'],
  ['Keep as is', '保留原样'],
  ['Disable effect', '关闭效果'],
  ['Linear gradient', '线性渐变'],
  ['Custom', '自定义'],
  ['Radial gradient', '径向渐变'],
  ['Outer glow (zero offset)', '外发光（零偏移）'],
  ['Two-layer light', '双层光影'],
  ['Overline is a separate line in PPTX; adjust its length after editing text.', 'PPTX 中上划线为独立线，改字后需手动调整线长。'],
  ['Source effect parameters cannot be fully read; keeping them as is is safe, customizing overrides them uniformly.', '原字效参数无法完整读取；保留原样不受影响，自定义会统一覆盖。'],
  ['Mixed value', '混合值'],
  ['Cannot read source effect', '无法读取源效果'],
  ['Off', '关闭'],
  ['Clear override', '清除覆盖'],
  ['Choose color', '选择颜色'],
  [' (embedded font)', '（内嵌字体）'],
  ['Unknown', '无法确定'],
  // source editor
  ['Reconstruction source', '重建源码'],
  ['Preview first, then save a new version. This layer is re-laid out from the content and style here; other layers stay.', '预览确认后保存新版本。此图层使用这里的内容与样式重新排版，其他图层保留。'],
  ['Content', '内容'],
  ['Text / LaTeX', '文字 / LaTeX'],
  ['Line spacing (px)', '行距（px）'],
  ['Selection color', '选区颜色'],
  ['Color selected source', '给选中源码着色'],
  ['Layout, path and effect parameters', '排版、路径与字效参数'],
  ['Source parameters', '源码参数'],
  ['SVG source', 'SVG 源码'],
  ['New version preview', '新版本预览'],
  ['Restore original source', '恢复原始源码'],
  ['Cancel', '取消'],
  ['Generate preview', '生成预览'],
  ['Save this version', '保存此版本'],
  ['Source changed; previous local selections were cleared. Select a range again to set styles.', '源码已改变，原局部选区已清除；可重新选择范围设置样式。'],
  ['Parameters changed', '参数已修改'],
  ['Parameters are incomplete', '参数格式尚不完整'],
  ['Parameters incomplete: ', '参数格式不完整：'],
  ['Select the text or formula fragment to color first.', '请先在源码中选中要着色的文字或公式片段。'],
  ['Selection set; generate a preview.', '选区已设置，请生成预览。'],
  ['Original source loaded; preview before saving.', '已载入原始源码，预览后可保存。'],
  ['Rebuilding preview…', '正在重建预览…'],
  ['Preview ready. PPTX uses this version after saving.', '预览已就绪。保存后 PPTX 将使用此版本。'],
  ['This layer has no restorable reconstruction source', '此图层没有可恢复的重建源码'],
  // mask editor
  ['Mask reference failed to load', '蒙版参考图加载失败'],
  ['Fix extraction or material mask', '修正提取或材质蒙版'],
  ['Sample region', '取样区域'],
  ['Region x, y, width, height', '区域 x, y, 宽, 高'],
  ['Load region', '载入区域'],
  ['Brush size', '笔刷大小'],
  ['Black region', '黑色区域'],
  ['White region', '白色区域'],
  ['All white', '全部白色'],
  ['Use this mask', '使用此蒙版'],
  ['Enter a valid region', '请输入有效区域'],
  ['Sample region exceeds the source image', '取样区域超出原图'],
  ['Red overlay marks the black mask region.', '红色覆盖表示黑色蒙版区域。'],
  ['Mask added to this revision; generate a preview.', '蒙版已加入本次修订，请生成预览。'],
  ['Extraction mask: white keeps source pixels, black becomes transparent.', '提取蒙版：白色保留原图像素，黑色变为透明。'],
  ['Material donor mask: white is usable material, black needs completion. Applies to fills in this layer that share this sample box.', '材质 donor 蒙版：白色为可用取材，黑色为需要补全的区域。应用于本层共用此取样框的填充。'],
  ['Click "Load region" to start brushing.', '点击“载入区域”开始笔刷修正。'],
  // structure editor
  ['Content and layer structure', '内容与图层结构'],
  ['Action', '操作'],
  ['Split by content unit', '按内容单元拆分'],
  ['Group selected layers', '组合选中图层'],
  ['Ungroup', '取消组合'],
  ['Duplicate as new layer', '复制为新图层'],
  ['Delete selected layers', '删除选中图层'],
  ['Revert the last source or structure revision', '回退上次源码或结构修订'],
  ['Group name / attribution', '组合名称 / 归属'],
  ['Group', '组合'],
  ['Groups keep internal text, formulas and shapes; members must be contiguous in stacking order. Reverting restores the page snapshot before that revision.', '组合保留内部文字、公式和形状；成员需层序连续。回退会恢复该次修订前的页面快照。'],
  ['Preview structure', '预览结构'],
  ['Save structure', '保存结构'],
  // misc
  ['Editor request failed', '编辑器请求失败'],
  ['Invalid SVG preview', '无效的 SVG 预览'],
  ['Unknown layer ', '未知图层 '],
  ['Canvas text fragment ', '画布文字片段 '],
  // parameterised
  ['{n} images unsaved', '{n} 张图片未保存'],
  ['{n} layers loaded', '{n} 个图层已载入'],
  ['{id} / {mode}', '{id} / {mode}'],
  ['{visible} / {total} layers visible · {w} × {h} source', '{visible} / {total} 图层可见 · {w} × {h} 原图'],
  ['{id}{locked} · {w} × {h}', '{id}{locked} · {w} × {h}'],
  ['{id} · X {x} / Y {y}{locked}', '{id} · X {x} / Y {y}{locked}'],
  ['Fragment {n}', '片段 {n}'],
  ['Text fragment {n}', '文字片段 {n}'],
  ['Pattern {n} · {w} × {h}', '纹样 {n} · {w} × {h}'],
  ['Mixed · {values}', '混合 · {values}'],
  ['{slides} pages · {textboxes} text boxes · {shapes} shapes · {images} images', '共 {slides} 页 · {textboxes} 个文本框 · {shapes} 个形状 · {images} 张图片'],
  ['; {n} hidden layers not exported', '；{n} 个隐藏图层未导出'],
  ['Fonts are embedded in the PPTX.', '所用字体已嵌入 PPTX。'],
  ['Full font files kept.', '保留完整字库。'],
  ['Common Chinese, symbols and this deck\'s characters kept.', '保留常用中文、符号及本稿用字。'],
  ['This deck\'s characters and basic glyphs kept.', '保留本稿用字及基础字符。'],
  ['Confirm the editing result in your local presentation software.', '请在本地演示软件确认编辑效果。'],
  ['This export has no text fonts to embed.', '本次没有需要嵌入的文本字体。'],
  ['Some fonts could not be embedded in the PPTX.', '部分字体未能嵌入 PPTX。'],
  ['Fonts were not embedded in the PPTX.', '字体未嵌入 PPTX。'],
  ['Check the report and install them on the editing machine: {fonts}.', '请查看报告，并在编辑机器安装：{fonts}。'],
  ['Located "{label}"; adjust, then Save and export again', '已定位「{label}」，调整后请先 Save，再重新导出'],
  ['Source stroke {w} px · {paint}', '源描边 {w} px · {paint}'],
  ['Source decoration {list}', '源装饰 {list}'],
  ['Preview: {before} → {after} layers, {groups} groups.', '预览：{before} → {after} 个图层，{groups} 个组合。'],
];

const DICT = new Map(MESSAGES);

function format(text, vars) {
  return vars ? text.replace(/\{(\w+)\}/g, (match, key) => (vars[key] ?? match)) : text;
}

export function t(en, vars) {
  return format(current === 'zh' ? (DICT.get(en) ?? en) : en, vars);
}

export const L = (en, zh) => (current === 'zh' ? zh : en);

const ATTRS = [['title', 'zh-title'], ['aria-label', 'zh-aria'], ['placeholder', 'zh-placeholder'], ['alt', 'zh-alt']];

function translateText(node) {
  const raw = node.nodeValue;
  const key = raw.trim();
  if (!key) return;
  const zh = DICT.get(key);
  if (!zh || zh === key) return;
  node.nodeValue = raw.replace(key, zh);
}

function translateAttr(el, attr) {
  const value = el.getAttribute(attr);
  if (!value) return;
  const zh = DICT.get(value.trim());
  if (zh && zh !== value) el.setAttribute(attr, zh);
}

export function applyStatic(root = document) {
  document.documentElement.lang = current === 'zh' ? 'zh-CN' : 'en';
  if (current !== 'zh') return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) translateText(walker.currentNode);
  for (const el of root.querySelectorAll('*')) {
    for (const [attr] of ATTRS) if (el.hasAttribute(attr)) translateAttr(el, attr);
  }
}

function observe() {
  if (current !== 'zh') return;
  const observer = new MutationObserver(records => {
    for (const record of records) {
      if (record.type === 'characterData') translateText(record.target);
      else if (record.type === 'attributes') translateAttr(record.target, record.attributeName);
      else for (const node of record.addedNodes) {
        if (node.nodeType === Node.TEXT_NODE) translateText(node);
        else if (node.nodeType === Node.ELEMENT_NODE) applyStatic(node);
      }
    }
  });
  observer.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS.map(([attr]) => attr) });
}

function wireToggle() {
  const button = document.getElementById('lang-toggle');
  if (!button) return;
  button.textContent = current === 'zh' ? 'EN' : '中文';
  button.title = L('Switch to Chinese', '切换到英文');
  button.setAttribute('aria-label', button.title);
  button.onclick = () => setLang(current === 'zh' ? 'en' : 'zh');
}

function start() {
  applyStatic();
  observe();
  wireToggle();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
else start();
