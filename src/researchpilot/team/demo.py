"""An explicitly scripted three-member offline exercise for the learning-system goal."""

from typing import NamedTuple

DEMO_NAMES = {
    "demo-course": "课程设计师",
    "demo-design": "界面设计师",
    "demo-code": "交互工程师",
}

_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'">
  <title>晴岛 · Web 入门</title>
  <link rel="stylesheet" href="style.css">
  <script defer src="app.js"></script>
</head>
<body>
  <header>
    <svg aria-hidden="true" viewBox="0 0 42 42" width="40" height="40">
      <circle cx="21" cy="21" r="21" fill="#175750"/>
      <circle cx="22" cy="13" r="6" fill="#ffbc76"/>
      <path d="M6 26Q14 14 22 23T37 22M9 30Q15 23 22 29T33 28" fill="none" stroke="#e3f5e6" stroke-width="3"/>
    </svg>
    <strong>晴岛</strong><span>自学手账</span><time id="date"></time>
  </header>
  <main>
    <section class="hero">
      <svg class="landscape" aria-hidden="true" viewBox="0 0 640 260" preserveAspectRatio="xMaxYMax meet">
        <circle cx="422" cy="102" r="66" fill="#ffb06b"/>
        <path d="M115 200Q260 93 346 138T640 78V260H115" fill="#a8ccc0"/>
        <path d="M80 237Q192 106 336 183Q431 195 520 127T640 83V260H80" fill="#65a69c"/>
        <path d="M0 260Q143 169 288 204T640 132V260" fill="#367e78"/>
        <path d="M372 260Q426 205 508 198T640 156V260" fill="#16574f"/>
        <path d="M246 69q8-4 14 5q1-9 10-12m39-15q7-2 11 4q1-7 9-9" fill="none" stroke="#16574f" stroke-width="3" stroke-linecap="round"/>
        <path d="M529 189v-56m-20 24 20-54 20 54zm-5 19 25-54 25 54zM570 173v-52m-18 37 18-54 18 54z" fill="#16574f" stroke="#16574f" stroke-width="4"/>
      </svg>
      <div class="summary">
        <small>第一课 &nbsp; / &nbsp; WEB 入门</small>
        <h1>从一张网页开始</h1>
        <p>认识结构、样式与交互，动手写第一张网页。</p>
        <div class="meter"><progress id="progress" aria-label="计划进度" value="0" max="3"></progress>
          <strong id="count" aria-live="polite"></strong></div>
      </div>
    </section>
    <div class="columns">
      <section class="panel plan">
        <h2>学习计划</h2>
        <ul id="tasks" aria-label="打卡清单"></ul>
        <form id="add">
          <input id="title" aria-label="新目标" maxlength="60" placeholder="添加自己的学习目标" required>
          <button>添加</button>
        </form>
        <p class="hint" role="status" id="saved">勾选清单完成打卡，进度仅保存在当前浏览器。</p>
      </section>
      <section class="panel">
        <div class="tabs">
          <button id="cards" aria-pressed="true">知识卡</button>
          <button id="quiz" aria-pressed="false">随堂测</button>
        </div>
        <div id="study" aria-live="polite"></div>
      </section>
    </div>
    <noscript>请允许此本地页面运行 JavaScript 以使用打卡和练习。</noscript>
  </main>
  <footer>晴岛学习手账 &nbsp; · &nbsp; 离线课程 &nbsp; / &nbsp; 01</footer>
</body>
</html>
"""

_CSS = """*{box-sizing:border-box}
:root{color:#153b39;background:#f6f6f1;font:16px/1.65 system-ui,"Microsoft YaHei",sans-serif}
body{width:min(1060px,92%);margin:auto}
header,.meter,form,.tabs,.actions,li,label{display:flex;align-items:center;gap:12px}
header{height:92px}
header strong{font-size:23px;letter-spacing:.08em}
header span,footer,.hint,time{font-size:13px;color:#5b716e}
header span{padding-left:13px;border-left:1px solid #cdd8d3}
time{margin-left:auto}
.hero{position:relative;overflow:hidden;border-radius:24px;background:#dff0e7}
.landscape{position:absolute;right:0;bottom:0;width:59%;height:100%}
.summary{position:relative;padding:38px 44px}
small{font-weight:700;color:#296a61;letter-spacing:.08em}
h1{font-size:clamp(28px,3.8vw,42px);letter-spacing:.03em;margin:7px 0 0}
p{margin:6px 0;color:#415f5a}
.meter{margin-top:25px;font-size:14px}
progress{border:0;width:min(225px,58%);height:9px;accent-color:#185a51;border-radius:8px;overflow:hidden}
progress::-webkit-progress-bar{background:#bfdcd0}
progress::-webkit-progress-value{background:#185a51;border-radius:8px}
.columns{display:grid;grid-template-columns:1fr 1.08fr;gap:22px;margin-top:22px;align-items:start}
.panel{background:white;padding:28px;border:1px solid #e4e7df;border-radius:21px;min-width:0;box-shadow:0 5px 18px #223d2b05}
h2{font-size:21px;margin:0}
ul{padding:0;margin:12px 0 20px;list-style:none}
li{padding:15px 0;border-bottom:1px solid #e9eee8}
label{flex:1;cursor:pointer;overflow-wrap:anywhere;min-width:0}
input,button{font:inherit}
input[type=checkbox]{margin:0;accent-color:#175750;width:20px;height:20px;flex-shrink:0;cursor:pointer}
input:checked+span{color:#677b74;text-decoration:line-through}
#title,button{padding:9px 16px;border:1px solid transparent;border-radius:11px;font-size:15px}
#title{flex:1;min-width:0;background:#f8faf7;border-color:#dbe3df}
button{background:#185a51;color:#fff;font-weight:600;cursor:pointer}
button:hover:enabled{background:#0b433d;color:white}
button:focus-visible,input:focus-visible{outline:3px solid #bc6814;outline-offset:3px}
button:disabled{cursor:default}
.quiet,.tabs button{background:#f1f5f2;color:#3b605a}
.quiet:disabled{opacity:.48}
.remove{font-size:14px;padding:4px 8px;color:#60736b;background:white}
.hint{margin:16px 0 0}
.tabs{gap:6px}
.tabs button[aria-pressed=true]{background:#175750;color:white}
.card{background:#fff3db;padding:19px 22px;margin:18px 0;border-radius:15px}
.card small{color:#885015}
h3{font-size:19px;margin:8px 0}
code{display:block;margin-top:16px;font-size:14px;color:#734822;overflow-wrap:anywhere;white-space:pre-wrap}
.actions{justify-content:flex-end;gap:10px}
.choice{background:#fff;border-color:#d6e2dc;color:#294942;display:block;width:100%;margin:8px 0;text-align:left}
.right{background:#e4f3ea;border-color:#68a689}
.wrong{background:#fee8e0;border-color:#dd937c}
footer{text-align:center;padding:27px}
@media(max-width:940px){
 .summary{padding:30px}
 .landscape{width:52%}
 .summary p{max-width:54%}
 .panel{padding:21px}
}
@media(max-width:770px){
 .columns{grid-template-columns:1fr;gap:15px;margin-top:15px}
 header{height:76px;gap:8px}
 header span{display:none}
 .summary{padding:23px 20px 116px}
 .summary p{max-width:none;font-size:14px}
 .meter{margin-top:14px}
 .landscape{width:100%;height:123px}
 .panel{padding:19px}
 .card{padding:16px}
 .actions button{padding:8px 12px}
}
"""

_JS = """'use strict';
const byId = id => document.getElementById(id);
const units = [
  {
    title: "用 HTML 标记页面结构", topic: "HTML",
    note: "HTML 用标签表达内容的含义。主标题用 h1 标记，段落用 p 标记。试着在编辑器里改写这两行。",
    code: "<h1>我的岛屿</h1>\\n<p>欢迎来做客。</p>",
    question: "想为网页添加主标题，该用哪个元素？",
    options: ["<p>", "<h1>", "<button>"], correct: 1,
    why: "h1 表示最高级别的标题。p 是段落，button 是按钮。"
  },
  {
    title: "用 CSS 调整文字颜色", topic: "CSS",
    note: "CSS 通过选择器定位元素，再为元素设置样式。下面的规则会将所有一级标题设置为深绿色。",
    code: "h1 { color: #175750; }",
    question: "哪条 CSS 声明会改变标题文字的颜色？",
    options: ["padding: 8px;", "background: green;", "color: green;"], correct: 2,
    why: "color 控制文字前景色，background 控制背景，padding 设置内边距。"
  },
  {
    title: "用 JavaScript 响应点击", topic: "JavaScript",
    note: "JavaScript 能监听事件并更新网页。下面的例子在已有按钮被点击时改变它的文字。",
    code: "const b = document.querySelector('button');\\nb.addEventListener('click', () => {\\n  b.textContent = '已打卡';\\n});",
    question: "应该监听哪个事件来响应按钮点击？",
    options: ["click", "scroll", "resize"], correct: 0,
    why: "click 表示点击或激活按钮，scroll 与滚动有关，resize 与尺寸变化有关。"
  }
];
function element(tag, text, cls = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  return node;
}
function button(text, handle, cls) {
  const btn = element("button", text, cls);
  btn.type = "button";
  btn.addEventListener("click", handle);
  return btn;
}

const storage = "qingdao.study.1:" + location.pathname;
let tasks = units.map(u => ({title:u.title, done:false}));
function unsaved() {
  byId("saved").textContent = "浏览器未能保存记录，进度仅在本页有效。";
}
try {
  const saved = JSON.parse(localStorage.getItem(storage));
  if (Array.isArray(saved) && saved.length >= units.length && saved.length <= 60 &&
      saved.every(t => t && typeof t.title === "string" && t.title.length <= 60 &&
                       typeof t.done === "boolean")) tasks = saved;
} catch { unsaved(); }
byId("date").textContent = new Date().toLocaleDateString("zh-CN", {
  month:"long",day:"numeric",weekday:"long"
});
function progress() {
  const count = tasks.filter(t => t.done).length;
  byId("progress").max = tasks.length;
  byId("progress").value = count;
  byId("count").textContent = count + " / " + tasks.length + " 已完成";
}
function save() {
  progress();
  try { localStorage.setItem(storage, JSON.stringify(tasks)); }
  catch { unsaved(); }
}
function renderTasks() {
  byId("tasks").replaceChildren();
  tasks.forEach((task,i) => {
    const row = document.createElement("li");
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = task.done;
    box.addEventListener("change", () => { task.done = box.checked; save(); });
    label.append(box, element("span", task.title));
    row.append(label);
    if (i >= units.length) {
      const remove = button("移除", () => {
        tasks.splice(i,1);
        renderTasks();
        save();
      }, "remove");
      remove.setAttribute("aria-label","移除 " + task.title);
      row.append(remove);
    }
    byId("tasks").append(row);
  });
  byId("title").disabled = tasks.length >= 60;
  byId("add").querySelector("button").disabled = tasks.length >= 60;
  progress();
}
byId("add").addEventListener("submit", event => {
  event.preventDefault();
  const field = byId("title");
  const title = field.value.trim();
  if (!title || tasks.length >= 60) return;
  tasks.push({title,done:false});
  field.value = "";
  renderTasks();
  save();
  field.focus();
});
renderTasks();

const study = byId("study");
let index = 0, answers = [];
function highlight(cards) {
  byId("cards").setAttribute("aria-pressed", String(cards));
  byId("quiz").setAttribute("aria-pressed", String(!cards));
}
function card() {
  highlight(true);
  const u = units[index];
  const body = element("div", "", "card");
  body.append(element("small", u.topic + " · " + (index+1) + " / " + units.length),
              element("h3", u.title), element("p", u.note), element("code", u.code));
  const actions = element("div", "", "actions");
  const prev = button("上一张", () => { index--; card(); }, "quiet");
  prev.disabled = index === 0;
  const next = index+1 === units.length ? button("开始小测", quiz)
    : button("下一张", () => { index++; card(); });
  actions.append(prev,next);
  study.replaceChildren(body,actions);
}
function quiz() {
  highlight(false);
  const n = answers.length;
  const body = element("div", "", "card");
  study.replaceChildren(body);
  if (n === units.length) {
    const wrong = units.filter((u,i) => u.correct !== answers[i]);
    body.append(element("small","本轮成绩"),
      element("h3","答对 " + (n - wrong.length) + " / " + n + " 题"),
      element("p", wrong.length ? "建议复习 " + wrong.map(u => u.topic).join("、") : "全部答对，试着写一张自己的网页吧。"));
    study.append(button("再测一次", () => { answers = []; quiz(); }));
    return;
  }
  const u = units[n];
  body.append(element("small", "第 " + (n+1) + " / " + units.length + " 题"), element("h3", u.question));
  const options = u.options.map((label,i) => button(label, () => {
    answers.push(i);
    options.forEach(el => { el.disabled = true; });
    options[u.correct].classList.add("right");
    if (i !== u.correct) options[i].classList.add("wrong");
    const next = button(n+1 === units.length ? "查看成绩" : "下一题", quiz);
    study.append(element("p", (i === u.correct ? "答对了！" : "再想一想。" ) + u.why),next);
    next.focus();
  },"choice"));
  study.append(...options);
}
byId("cards").addEventListener("click",card);
byId("quiz").addEventListener("click",quiz);
card();
"""


class _Role(NamedTuple):
    strength: str
    title: str
    proposal: str
    path: str
    content: str
    scores: tuple[int, int, int]
    reason: str
    delivery: str

    def bid(self):
        return dict(zip(("t1", "t2", "t3"), self.scores, strict=True))


# Demo votes intentionally agree on the three distinct strengths. The shared
# team solver still has to match votes to tasks as in a real run.
_ROLES = {
    "demo-course": _Role(
        "课程结构与语义化页面",
        "组织学习路径",
        "我来安排从计划到练习的顺序，在 index.html 中定义打卡、知识卡和小测区域。",
        "index.html",
        _HTML,
        (97, 42, 18),
        "我擅长拆分教学环节，适合把三个知识点和练习串成一节课。",
        "清单与练习各有独立的容器，打卡进度放在页面顶端。",
    ),
    "demo-design": _Role(
        "视觉设计与响应式布局",
        "设计学习界面",
        "我来用 style.css 区分进度、学习计划和练习区域，为手机布局与键盘操作提供样式。",
        "style.css",
        _CSS,
        (33, 99, 32),
        "我擅长把课程内容排成适合不同屏幕的页面。",
        "宽屏并排展示清单和练习，窄屏切为单栏，并允许代码换行。",
    ),
    "demo-code": _Role(
        "交互逻辑与本地状态管理",
        "实现打卡和测验",
        "我来写 app.js，处理新增计划、打卡进度、知识卡切换和测验反馈。",
        "app.js",
        _JS,
        (39, 37, 98),
        "我擅长维护学习状态、持久化计划和核算测验结果。",
        "打卡记录保存在浏览器里，小测作答后锁定选项并给出解析。",
    ),
}
_CONTRACT = (
    "交付同目录下的 index.html、style.css、app.js。离线 Web 入门课使用 "
    "#tasks、#add 和 #progress 管理计划，#cards 和 #quiz 切换 #study 的内容。"
    "用 .columns 布局，.card 展示知识点，.right 和 .wrong 区分答题结果。"
    "不依赖网络，不发送个人进度。"
)
# Each pair is indexed by the member receiving the question. A reply commits
# to the interface only after the matching request actually reaches that role.
_DISCUSSION = {
    "demo-design": (
        "计划和知识卡并排方便对照，但手机上代码会被挤出屏幕。你能在窄屏改为单栏，保留代码换行吗？",
        "同意。宽度不超过 770 像素时我会切换成单栏，让计划在前，知识卡在后，长代码在卡内换行。",
    ),
    "demo-code": (
        "我会给正确和错误的选项分别设置 .right 和 .wrong。答题反馈只靠颜色不够，能加解析并防止重复计分吗？",
        "同意。答题后我会锁定本题选项，显示判断和文字解析，再把焦点移到下一步按钮，避免重复计分。",
    ),
    "demo-course": (
        "为了让计划与小测分开更新，能将清单放在 #tasks，练习放在 #study，并预留 #progress 进度条吗？",
        "同意。我会提供 #tasks、#study 和 #progress 三个独立节点。清单只记录打卡，测验分数留在练习区。",
    ),
}


def _next(model):
    members = tuple(DEMO_NAMES)
    return members[(members.index(model) + 1) % len(members)]


_CHECKS = {
    "demo-course": (
        "style.css",
        (".columns", ".card", ".right", ".wrong", "@media", ":focus-visible"),
        "样式涵盖双栏、知识卡、答题反馈、窄屏适配和键盘焦点。",
    ),
    "demo-design": (
        "app.js",
        (
            'byId("tasks")',
            'byId("progress")',
            'byId("study")',
            '"card"',
            '"right"',
            '"wrong"',
            "localStorage.setItem",
        ),
        "脚本使用了约定的进度条和知识卡容器，包含作答反馈样式及本地保存入口。",
    ),
    "demo-code": (
        "index.html",
        (
            'href="style.css"',
            'defer src="app.js"',
            'id="tasks"',
            'id="progress"',
            'id="add"',
            'id="title"',
            'id="study"',
            'id="cards"',
            'id="quiz"',
            'id="count"',
            'id="date"',
            'id="saved"',
        ),
        "页面引用了两个本地资源，并提供了脚本所需的计划、进度、练习与状态节点。",
    ),
}


def respond(model: str, phase: str, data: dict) -> dict:
    """Return a fresh phase response without invoking models, tools or file I/O."""
    if model not in _ROLES:
        raise ValueError("Unknown offline team role")
    role = _ROLES[model]
    if phase == "proposing":
        return dict(strength=role.strength, proposal=role.proposal)
    if phase == "planning":
        return dict(
            contract=_CONTRACT,
            tasks=[dict(title=r.title, detail=r.proposal) for r in _ROLES.values()],
        )
    if phase == "peer_scoring":
        # These are simulated judgements, independent of the role's own bid.
        examples = {
            "demo-course": {
                "demo-design": (
                    (45, 97, 38),
                    "提案覆盖手机布局和键盘焦点，适合负责界面样式。",
                ),
                "demo-code": (
                    (36, 42, 96),
                    "方案包含进度保存和答题判分，适合负责状态管理。",
                ),
            },
            "demo-design": {
                "demo-course": (
                    (96, 53, 32),
                    "提出了清单和知识卡的页面结构，适合组织学习路径。",
                ),
                "demo-code": (
                    (40, 56, 93),
                    "能完成打卡和测验交互，需与界面设计约定反馈样式。",
                ),
            },
            "demo-code": {
                "demo-course": (
                    (92, 40, 55),
                    "明确了打卡和练习区的分界，便于分别绑定事件。",
                ),
                "demo-design": (
                    (48, 94, 49),
                    "能让清单在窄屏保持可读，进度保存需要另行实现。",
                ),
            },
        }
        reviews = {}
        others = [key for key in DEMO_NAMES if key != model]
        for peer, key in zip(data["peers"], others, strict=True):
            scores, reason = examples[model][key]
            reviews[peer["id"]] = dict(
                scores=dict(zip(("t1", "t2", "t3"), scores, strict=True)), reason=reason
            )
        return dict(reviews=reviews)
    if phase == "bidding":
        return dict(scores=role.bid(), reason=role.reason)
    if phase == "discussing":
        target = _next(model)
        if data["peer"]["model"] != target:
            raise ValueError("Unexpected demo discussion partner")
        return dict(message=f"{DEMO_NAMES[target]}，{_DISCUSSION[target][0]}")
    if phase == "responding":
        incoming = data["incoming"]
        question, reply = _DISCUSSION[model]
        sender = incoming.get("model")
        final = role.bid()
        if (
            sender not in DEMO_NAMES
            or _next(sender) != model
            or question not in incoming.get("text", "")
        ):
            return dict(
                decision="clarify",
                reply="请再确认希望我负责的文件和接口，暂时保留原分工意向。",
                scores=final,
            )
        final[max(final, key=final.get)] = 100
        return dict(
            decision="agree", reply=f"{DEMO_NAMES[sender]}，{reply}", scores=final
        )
    if phase == "working":
        return dict(
            output=f"已起草 {role.path}。{role.delivery}",
            files=[dict(path=role.path, content=role.content)],
        )
    if phase == "reviewing":
        target, markers, note = _CHECKS[model]
        files = data.get("peer", {}).get("files", [])
        text = next(
            (f.get("content", "") for f in files if f.get("path") == target), ""
        )
        ok = all(marker in text for marker in markers)
        result = note if ok else "文件或约定的接口不完整，请检查同目录引用和节点名称。"
        return dict(review=f"静态核对 {target}。{result}", needs_revision=not ok)
    if phase == "synthesizing":
        return dict(
            answer=(
                "离线演示已整理出「晴岛」学习手账的三个文件草稿。"
                "将 index.html、style.css、app.js 保存在同一目录，用浏览器打开 index.html。\n\n"
                "先添加学习目标，阅读 HTML、CSS 和 JavaScript 知识卡，再通过随堂测查看反馈。"
                "完成学习后，勾选对应计划即可打卡。\n\n"
                "演示采用固定课程与分工，互审只核对文件接口。计划与打卡记录依赖浏览器本地存储，"
                "不跨设备同步。小测成绩仅保留到本次页面关闭或刷新。"
            )
        )
    raise ValueError("Unknown offline team phase")
