// Installed in the diagnostic window opened by --control and the authenticated control_url page.
function initInspectionControl() {
  if (window.__inspectionControlInit || !window.inspectionControl || !document.querySelector("#picture")) return;
  window.__inspectionControlInit = true;
  const picture = document.querySelector("#picture");
  const header = document.querySelector("header");
  const footer = document.querySelector("footer");
  const take = document.createElement("button");
  const camera = document.createElement("button");
  const record = document.createElement("button");
  const quit = document.createElement("button");
  quit.textContent = "结束诊断";
  quit.onclick = () => window.inspectionControl({type:"quit"});
  const note = document.createElement("span");
  const coordHud = document.createElement("span");
  coordHud.className = "coord";
  coordHud.textContent = "坐标: -";
  header.insertBefore(coordHud, header.lastElementChild);
  take.className = "primary";
  quit.className = "end";
  note.className = "note";
  footer.replaceChildren(take, camera, record, note, quit);
  document.title = "云游戏诊断台";
  document.querySelector("header strong").textContent = document.title;
  const editor = document.createElement("details");
  editor.innerHTML = `<summary>步骤编排</summary>
    <label>动作模板<select><option value="">选择模板</option></select></label>
    <label>诊断指令（JSON 数组）<textarea rows="4" spellcheck="false"></textarea></label>
    <div class="actions">
      <label>从第 <input type="number" min="1" value="1"> 步</label>
      <button class="primary" type="button" data-role="run">重载并执行</button>
      <button type="button" data-role="pick">拾取画面坐标</button>
    </div><output aria-live="polite"></output>`;
  const area = editor.querySelector("textarea"), start = editor.querySelector("input");
  const run = editor.querySelector('[data-role="run"]'), pick = editor.querySelector('[data-role="pick"]'), feedback = editor.querySelector("output");
  const presets = [
    ["重载+状态", [{name:"reload"},{name:"session_status"}]],
    ["即刻落槌：从大世界核对大厅", [{name:"auction_lobby",snapshot:false}]],
    ["即刻落槌：从大厅核对竞拍历史并返回", [{name:"auction_history",snapshot:false}]],
    ["即刻落槌：只读观察当前画面", [{name:"auction_observe",snapshot:false}]],
    ["即刻落槌：海贝场免费分红一局（会匹配）", [{name:"auction_live",auction:{mode:"dividend"},record_batch:"auction-sea",snapshot:false}]],
    ["即刻落槌：首轮试填，停在确认前", [{name:"auction_prefill",auction:{spend_limit:8000},snapshot:false}]],
    ["点击/按键宏示例", [{type:"sequence",steps:[{type:"click",x:0.5,y:0.5,button:"middle"},{type:"hold",key:"w",seconds:0.5},{type:"key",key:"Space"},{type:"wait",seconds:0.3}]}]],
    ["出拘留所", [{name:"overworld_v2_survey",stage:"detention",execute:true,teleport:true}]],
    ["警车: F1消星", [{name:"overworld_v2_survey",stage:"tutorial",execute:true}]],
    ["残虹连续刷星（停车点起步）", [{name:"overworld_v2_survey",stage:"wanted",execute:true}]],
    ["零星公路：验证镜头和步行", [{name:"overworld_v2_survey",stage:"camera_motion_probe",execute:true}]],
    ["飞鸟身旁：连跳 A → 隐身上警车", [{name:"overworld_v2_survey",stage:"stealth_probe",execute:true}]],
    ["停车点：刷星并取车", [{name:"overworld_v2_survey",stage:"acquire",execute:true,pause_after:true}]],
    ["警车驾驶位：进南门，巡场后消星", [{name:"overworld_v2_survey",stage:"driving",execute:true,clear_after_patrol:true}]],
    ["电话亭：取警车到示范门口并录像", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,gate_only:true,gate_target:"doorstep",measure_gate:true,hold_at_gate:true,record_rounds:true}]],
    ["电话亭：五轮示范门口停车并录像", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,gate_only:true,gate_target:"doorstep",measure_gate:true,rounds:5,hold_last_at_gate:true,record_rounds:true}]],
    ["示范门口：接管录制营内路线", [{name:"overworld_v2_survey",stage:"camp_reference",execute:true,snapshot:false}]],
    ["示范门口：实测营内路线并录像", [{name:"overworld_v2_survey",stage:"camp_circuit",execute:true,snapshot:false}]],
    ["出狱或电话亭：取警车到南门内固定点", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,target_camp_hour:12,weather:"晴",gate_only:true,hold_at_gate:true}]],
    ["电话亭：五轮定点停车，末轮接管", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,target_camp_hour:12,weather:"晴",gate_only:true,measure_gate:true,rounds:5,hold_last_at_gate:true}]],
    ["电话亭：连续十轮进门停车", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,target_camp_hour:12,weather:"晴",gate_only:true,measure_gate:true,rounds:10,hold_last_at_gate:true}]],
    ["门口：沿示范路线巡营并消星", [{name:"overworld_v2_survey",stage:"driving",execute:true,start:"camp_stop",clear_after_patrol:true}]],
    ["门内岔口：只验第 1–2 段", [{name:"overworld_v2_survey",stage:"driving",execute:true,start:"fork",end_leg_index:2}]],
    ["电话亭：上警车并巡营", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,target_camp_hour:12,weather:"晴",patrol:true,pause_after:true}]],
    ["电话亭：五轮完整巡营并录像", [{name:"overworld_v2_survey",stage:"accept_boarding",execute:true,patrol:true,gate_target:"doorstep",camp_route:"demonstration",rounds:5,record_rounds:true,snapshot:false}]],
    ["电话亭三轮巡营并消星", [{name:"overworld_v2_survey",stage:"accept_boarding",rounds:3,execute:true,target_camp_hour:12,weather:"晴",patrol:true,continue_on_failure:true}]],
    ["电话亭三轮取车计时，上车即试用消星", [{name:"overworld_v2_survey",stage:"accept_boarding",rounds:3,execute:true,target_camp_hour:12,weather:"晴"}]],
  ];
  const selector = editor.querySelector("select");
  presets.forEach(([label], index) => selector.add(new Option(label, String(index))));
  selector.onchange = () => {
    if (selector.value === "") return;
    const [label, steps] = presets[Number(selector.value)];
    area.value = JSON.stringify(steps, null, 2);
    start.value = "1";
    feedback.textContent = "已填入模板：" + label;
    selector.value = "";
  };
  area.value = JSON.stringify([{name:"reload"},{name:"session_status"}],null,2);
  document.querySelector(".rail").prepend(editor);
  let agentPanel;
  function renderAgent(state) {
    if (!state.agent) return;
    if (!agentPanel) {
      agentPanel = document.createElement("details");
      agentPanel.open = true;
      agentPanel.innerHTML = `<summary>剧情与跑图 Agent · 实验</summary>
        <div class="coord" style="margin-top:8px;overflow-wrap:anywhere"></div>
        <label>本轮目标<textarea maxlength="300" style="height:56px;font:inherit">朝当前追踪标记步行，接近目标后停下。</textarea></label>
        <label>接管并关闭手机菜单，交还后再开始。建议和执行都会向上方服务发送目标及游戏画面，可能计费。</label>
        <div class="actions">
          <label>最多 <input aria-label="Agent 最多步数" type="number" min="1" max="30" value="8"> 步</label>
          <button type="button" data-agent="preview">只建议一步</button>
          <button type="button" data-agent="run">执行本轮</button>
          <button type="button" class="primary" data-agent="stop" hidden>停止 Agent</button>
        </div><output aria-live="polite"></output>`;
      agentPanel.querySelector(".coord").textContent = state.agent.model + " · " + state.agent.host;
      const goal = agentPanel.querySelector("textarea"), steps = agentPanel.querySelector("input");
      const output = agentPanel.querySelector("output");
      for (const button of agentPanel.querySelectorAll("button")) {
        button.onclick = async () => {
          const mode = button.dataset.agent;
          const request = {goal:goal.value.trim(), steps:steps.valueAsNumber, execute:mode === "run"};
          button.disabled = true;
          try {
            await window.inspectionControl(mode === "stop" ? {type:"agent_stop"} : {type:"agent_start", request});
            output.textContent = "";
          } catch (e) { output.textContent = e.message; }
        };
      }
      document.querySelector(".rail").prepend(agentPanel);
    }
    const stop = agentPanel.querySelector('[data-agent="stop"]');
    for (const field of agentPanel.querySelectorAll("button,textarea,input")) {
      field.disabled = !state.ready || state.active || state.running;
    }
    stop.hidden = !state.agent.running;
    stop.disabled = !state.agent.running;
  }
  let planStep = -1, picking = false;
  pick.onclick = () => {
    picking = !picking;
    pick.textContent = picking ? "点画面拾取中…(再点取消)" : "拾取画面坐标";
    pick.style.background = picking ? "#2d5b3f" : "#202937";
    picture.style.pointerEvents = (id || picking) ? "auto" : "none";
    picture.style.cursor = picking ? "crosshair" : "";
  };
  run.onclick = async () => {
    run.disabled = true;
    try {
      const steps = JSON.parse(area.value);
      await window.inspectionControl({type:"schedule",steps,index:start.valueAsNumber-1});
      feedback.textContent = "";
      planStep = -1;
    } catch (e) { feedback.textContent = e.message; run.disabled = false; }
  };
  let id = null, acquiring = false, sending = false, queue = [];
  let recording = false, changingRecording = false, recordingMessage = "";
  const held = new Set();
  const buttons = ["left", "middle", "right"];
  function render(ready) {
    take.textContent = id ? "交还控制 (F8)" : "接管键鼠";
    take.disabled = acquiring || (!id && !ready);
    quit.disabled = !id && !ready;
    camera.hidden = !id;
    record.hidden = !id;
    record.disabled = changingRecording;
    record.textContent = recording ? "停车并保存为当前路线" : "录制营地路线";
    camera.textContent = "鼠标转向";
    picture.style.pointerEvents = (id || picking) ? "auto" : "none";
    note.textContent = id ? "点击画面操作 · Esc 退出鼠标转向 · 切出窗口交还控制"
                          : (ready ? "等待接管（可点「接管键鼠」或展开「步骤编排」发指令）" : "诊断正在执行，请稍候");
    if (id && recordingMessage) note.textContent = recordingMessage;
  }
  function reset() {
    id = null;
    recording = false;
    recordingMessage = "";
    held.clear();
    queue = [];
    if (document.pointerLockElement === picture) document.exitPointerLock();
    render(false);
  }
  async function relinquish() {
    if (!id) return;
    const old = id;
    reset();
    await window.inspectionControl({type:"return", id:old}).catch(() => {});
  }
  async function poll() {
    try {
      const state = await window.inspectionControl({type:"status", id});
      if (!state.active && id && !acquiring) reset();
      render(state.ready);
      renderAgent(state);
      run.disabled = !state.ready || state.active || state.running;
      if (state.step !== planStep) {
        planStep = state.step;
        try { start.value = Math.min(planStep+1, JSON.parse(area.value).length); } catch {}
      }
      if (!id) note.textContent = state.label ? "正在执行 " + state.label : state.message;
    } catch { reset(); }
    setTimeout(poll, 350);
  }
  async function drain() {
    if (sending) return;
    sending = true;
    try {
      while (id && queue.length) {
        const event = queue.shift();
        if (recording && performance.now() - event.queuedAt > 150) {
          throw new Error("驾驶输入排队超过 150 毫秒，本次录制已取消");
        }
        if (!await window.inspectionControl(event) && id === event.id) reset();
        if (recording && id === event.id && performance.now() - event.queuedAt > 150) {
          throw new Error("驾驶输入确认超过 150 毫秒，本次录制已取消");
        }
      }
    } catch (e) { feedback.textContent = e.message; editor.open = true; await relinquish(); }
    finally { sending = false; }
  }
  function send(event) {
    if (!id || changingRecording) return;
    if (recording && !(event.type === "move" ||
        (["key_down","key_up"].includes(event.type) && ["KeyW","KeyA","KeyS","KeyD","Space","ShiftLeft","ShiftRight"].includes(event.key)))) return;
    event.id = id;
    event.queuedAt = performance.now();
    const last = queue.at(-1);
    if (last && last.type === event.type && event.type === "move") {
      last.dx += event.dx;
      last.dy += event.dy;
    } else if (last && last.type === "point" && event.type === "point") {
      queue[queue.length - 1] = event;
    } else {
      queue.push(event);
    }
    drain();
  }
  take.onclick = async () => {
    if (id) return relinquish();
    acquiring = true;
    render(false);
    try {
      id = await window.inspectionControl({type:"take"});
      if (id && !document.hasFocus()) await relinquish();
    } catch { reset(); }
    finally { acquiring = false; render(false); take.blur(); }
  };
  record.onclick = async () => {
    if (!id || changingRecording) return;
    if (held.size) {
      recordingMessage = "请先松开全部按键再操作";
      return;
    }
    const owner = id;
    changingRecording = true;
    recordingMessage = "正在核对停车位置…";
    render(false);
    try {
      while (sending && id === owner) await new Promise(resolve => setTimeout(resolve, 5));
      if (id !== owner) return;
      const result = await window.inspectionControl({type:recording ? "record_save" : "record_begin", id});
      if (id !== owner || !result) return;
      recording = !recording;
      recordingMessage = recording ? "录制中 · WASD、Shift、空格及鼠标转向 · F8 放弃" : result;
    } catch (e) { recordingMessage = e.message; }
    finally { changingRecording = false; held.clear(); render(false); record.blur(); }
  };
  camera.onclick = () => picture.requestPointerLock().catch(() => {
    note.textContent = "未取得鼠标转向，可重新点击";
  });
  function position(event) {
    if (document.pointerLockElement === picture) return {};
    const rect = picture.getBoundingClientRect();
    const scale = Math.min(rect.width / picture.naturalWidth, rect.height / picture.naturalHeight);
    const w = picture.naturalWidth * scale, h = picture.naturalHeight * scale;
    const x = (event.clientX - rect.left - (rect.width - w) / 2) / w;
    const y = (event.clientY - rect.top - (rect.height - h) / 2) / h;
    return x >= 0 && x <= 1 && y >= 0 && y <= 1 ? {x, y} : null;
  }
  picture.onpointerdown = event => {
    const point = position(event);
    if (picking && !id && point) {
      event.preventDefault();
      const x = Number(point.x.toFixed(4)), y = Number(point.y.toFixed(4));
      try {
        const list = JSON.parse(area.value);
        if (Array.isArray(list)) {
          list.push({type:"click", x, y});
          area.value = JSON.stringify(list, null, 2);
          feedback.textContent = `已追加点击坐标 (${x}, ${y})`;
        }
      } catch {
        area.value = JSON.stringify([{type:"click", x, y}], null, 2);
        feedback.textContent = `已写入点击坐标 (${x}, ${y})`;
      }
      picking = false;
      pick.textContent = "拾取画面坐标";
      pick.style.background = "#202937";
      picture.style.cursor = "";
      picture.style.pointerEvents = id ? "auto" : "none";
      return;
    }
    if (!id || !point || !buttons[event.button]) return;
    event.preventDefault();
    picture.setPointerCapture(event.pointerId);
    send({type:"down", button:buttons[event.button], ...point});
  };
  picture.onpointerup = event => {
    if (buttons[event.button]) send({type:"up", button:buttons[event.button], ...position(event)});
  };
  window.addEventListener("pointermove", event => {
    const pt = position(event);
    if (pt && typeof pt.x === "number") {
      coordHud.textContent = `坐标: (${pt.x.toFixed(3)}, ${pt.y.toFixed(3)})`;
    }
  });
  picture.onpointermove = event => {
    if (document.pointerLockElement === picture) {
      send({type:"move", dx:event.movementX, dy:event.movementY});
    } else {
      const point = position(event);
      if (point) send({type:"point", ...point});
    }
  };
  picture.oncontextmenu = event => event.preventDefault();
  picture.onwheel = event => {
    if (!id) return;
    event.preventDefault();
    send({type:"wheel", dx:event.deltaX, dy:event.deltaY});
  };
  function keyboard(event) {
    if (!id) return;
    event.preventDefault();
    if (event.code === "F8") {
      if (event.type === "keydown") relinquish();
      return;
    }
    if (changingRecording) return;
    if (!/^(Key[A-Z]|Digit[0-9]|Shift(Left|Right)|Control(Left|Right)|Alt(Left|Right)|Space|Escape|Tab|Enter|Arrow(Left|Right|Up|Down)|F([1-9]|1[0-2])|Backspace)$/.test(event.code)) return;
    if (event.type === "keydown") {
      if (held.has(event.code)) return;
      held.add(event.code);
      send({type:"key_down", key:event.code});
    } else if (held.delete(event.code)) {
      send({type:"key_up", key:event.code});
    }
  }
  window.addEventListener("keydown", keyboard, true);
  window.addEventListener("keyup", keyboard, true);
  window.addEventListener("blur", relinquish);
  window.addEventListener("pagehide", relinquish);
  picture.addEventListener("pointercancel", relinquish);
  render(false);
  poll();
}
if (document.readyState === "loading") {
  window.addEventListener("DOMContentLoaded", initInspectionControl);
} else {
  initInspectionControl();
}
