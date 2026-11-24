"""Trusted left-button input restricted to the active cloud game surface."""
import asyncio
import os
import time

from cloud_nte.runtime.browser import TaskError

SURFACE = """() => {
  if (!window.__nteAttackPointer) {
    const pointer=window.__nteAttackPointer={};
    for(const type of ['pointerdown','pointerup']) document.addEventListener(type,e=>{
      if(e.isTrusted && e.button===0) pointer[type]={target:e.target.id || e.target.tagName,at:e.timeStamp};
    },true);
    document.addEventListener('pointermove',e=>{pointer.x=e.clientX;pointer.y=e.clientY;},true);
    window.addEventListener('blur',()=>{delete pointer.x;delete pointer.y;});
  }
  window.__nteAttackPointer.pointerdown=null;window.__nteAttackPointer.pointerup=null;
  const video = document.querySelector('#gameVideo video, #gameVideo canvas, #WelinkGameVideo');
  if (!video || document.hidden || !document.hasFocus()) return null;
  const box = video.getBoundingClientRect();
  if (!box.width || !box.height) return null;
  const x = box.left + box.width / 2, y = box.top + box.height / 2;
  const hit = document.elementFromPoint(x, y), lock = document.pointerLockElement;
  const game = e => e && (e === video || e.id === 'gamePlayLayer' ||
     e.id === 'WelinkGameVideo' || e.id === 'gameVideo' ||
     e.matches('#gamePlayLayer canvas, #gameVideo canvas, #gameVideo video'));
  if (!game(hit) || (lock && !game(lock))) return null;
  return {x,y,target:(lock || hit).id || (lock || hit).tagName,locked:!!lock,centered:Math.abs(window.__nteAttackPointer.x-x)<2 && Math.abs(window.__nteAttackPointer.y-y)<2};
}"""


async def basic_attack(game, duration, sleep=asyncio.sleep, *, ignore_interrupt=False):
    page = game.browser.page
    probe = os.getenv("CLOUD_NTE_ATTACK_PROBE") == "1" and not getattr(game, "attack_probe_saved", False)
    if probe:
        await game.capture_evidence("basic_attack_before")
    if hasattr(game, "checkpoint") and time.monotonic() - getattr(game, "combat_identity_at", -1e9) > 1:
        await game.checkpoint()
    surface = await page.evaluate(SURFACE)
    if not surface:
        raise TaskError("combat_surface_unavailable", "普攻落点未命中游戏输入层，已暂停战斗")
    if not surface["locked"] and not surface.get("centered"):
        await page.mouse.move(surface["x"], surface["y"])
        verified = await page.evaluate(SURFACE)
        if verified and verified["target"] == surface["target"] and not (verified["locked"] or verified["centered"]):
            # Browser pointermove delivery can lag the completed mouse.move.
            # Read again before sending any button event.
            await sleep(.05)
            verified = await page.evaluate(SURFACE)
        if not verified or verified["target"] != surface["target"] or not (verified["locked"] or verified["centered"]):
            raise TaskError("combat_surface_changed", "普攻前未能确认游戏输入层和鼠标落点",
                            details={"before": surface, "after_move": verified})
        surface = verified
    interrupt = None if ignore_interrupt else getattr(game, "audio_interrupt", None)
    if interrupt is not None and interrupt.is_set():
        return False
    down = time.monotonic()
    try:
        await page.mouse.down()
        if interrupt is None:
            await sleep(duration)
        else:
            try:
                await asyncio.wait_for(interrupt.wait(), timeout=duration)
            except TimeoutError:
                pass
    finally:
        await page.mouse.up()
    up = time.monotonic()
    received = await page.evaluate("""expected => {
      const {pointerdown:d,pointerup:u}=window.__nteAttackPointer;
      if (!d || !u || d.target!==expected || u.target!==expected || u.at<d.at)
        throw new Error('Game pointer delivery unconfirmed');
      return {down:d.at,up:u.at,target:d.target}
    }""", surface["target"])
    if probe:
        await game.capture_evidence("basic_attack_after")
        await asyncio.sleep(.12)
        await game.capture_evidence("basic_attack_followthrough")
        game.attack_probe_saved = True
    game.ctx.emit({"type": "combat_input", "details": {
        "key": "left", "target": surface["target"], "locked": surface["locked"],
        "browser_events": received, "down": down, "up": up,
    }})
