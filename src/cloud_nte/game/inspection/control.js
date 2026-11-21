// Installed only in the diagnostic window opened by --control.
window.addEventListener("DOMContentLoaded", () => {
  if (!window.inspectionControl || !document.querySelector("#picture")) return;
  const picture = document.querySelector("#picture");
  const footer = document.querySelector("footer");
  const take = document.createElement("button");
  const camera = document.createElement("button");
  const quit = document.createElement("button");
  quit.textContent = "结束诊断";
  quit.onclick = () => window.inspectionControl({type:"quit"});
  const note = document.createElement("span");
  footer.replaceChildren(take, camera, note, quit);
  footer.style.cssText += ";display:flex;align-items:center;justify-content:center;gap:12px";
  for (const button of [take, camera, quit]) {
    button.style.cssText = "padding:6px 12px;border:1px solid #566276;border-radius:5px;background:#202937;color:#fff;cursor:pointer";
  }
  document.title = "云游戏诊断台";
  document.querySelector("header strong").textContent = document.title;
  const editor = document.createElement("details");
  editor.innerHTML = `<summary>步骤编排</summary>
    <label>诊断动作（JSON 数组）<textarea rows="3" spellcheck="false"></textarea></label>
    <label>从第 <input type="number" min="1" value="1"> 步开始</label>
    <button type="button">重载并执行</button><output aria-live="polite"></output>`;
  editor.style.cssText = "margin:4px 16px;color:#d9e4f2";
  const area = editor.querySelector("textarea"), start = editor.querySelector("input");
  area.style.cssText = "display:block;width:100%;resize:vertical;max-height:24vh";
  start.style.width = "4em";
  const run = editor.querySelector("button"), feedback = editor.querySelector("output");
  area.value = JSON.stringify([{name:"reload"},{name:"session_status"}],null,2);
  footer.before(editor);
  let planStep = -1;
  run.onclick = async () => {
    run.disabled = true;
    try {
      const steps = JSON.parse(area.value);
      await window.inspectionControl({type:"schedule",steps,index:start.valueAsNumber-1});
      feedback.textContent = "";
      planStep = -1;
    } catch (e) { feedback.textContent = e.message; }
  };
  let id = null, acquiring = false, sending = false, queue = [];
  const held = new Set();
  const buttons = ["left", "middle", "right"];
  function render(ready) {
    take.textContent = id ? "交还控制 (F8)" : "接管键鼠";
    take.disabled = acquiring || (!id && !ready);
    quit.disabled = !id && !ready;
    camera.hidden = !id;
    camera.textContent = "鼠标转向";
    picture.style.pointerEvents = id ? "auto" : "none";
    note.textContent = id ? "点击画面操作 · Esc 退出鼠标转向 · 切出窗口交还控制"
                          : (ready ? "等待接管" : "诊断正在执行，请稍候");
  }
  function reset() {
    id = null;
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
        if (!await window.inspectionControl(event) && id === event.id) reset();
      }
    } catch { await relinquish(); }
    finally { sending = false; }
  }
  function send(event) {
    if (!id) return;
    event.id = id;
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
    if (!id || !point || !buttons[event.button]) return;
    event.preventDefault();
    picture.setPointerCapture(event.pointerId);
    send({type:"down", button:buttons[event.button], ...point});
  };
  picture.onpointerup = event => {
    if (buttons[event.button]) send({type:"up", button:buttons[event.button], ...position(event)});
  };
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
});
