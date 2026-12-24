"""The input layer covers the real browser but is absent from the preview canvas."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from cloud_nte.core.config import Settings
from cloud_nte.game.agent.providers import AgentProfile, Decision
from cloud_nte.game.common.cloud_editor import dismiss_editor, editor_state
from cloud_nte.game.common.visual import VisualGame
from cloud_nte.game.inspection.control import ControlArbiter
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.orchestration.tasks import TaskContext
from cloud_nte.runtime.browser import BrowserSession

pytestmark = pytest.mark.browser


async def load_pin(page):
    await page.set_content("""
        <style>
          *{margin:0;padding:0;box-sizing:border-box}
          .cover-panel{position:absolute;inset:0}
          section{display:flex;height:5.56vh;width:100%;background:white}
          input{width:82.5%} a{width:8.75%;text-align:center}
        </style>
        <div class="login-after-panel" hidden><div class="uid-panel"><span>1</span></div></div>
        <div id="gameVideo"><video id="WelinkGameVideo" autoplay muted></video></div>
        <div class="cover-panel"><section><input type="text">
        <a class="btn confirm">确认</a><a class="btn cancel">取消</a></section></div>
    """)
    await page.evaluate("""async () => {
        const canvas = document.createElement('canvas')
        canvas.width=1920; canvas.height=1080
        const ctx=canvas.getContext('2d'), video=document.querySelector('video')
        window.events=[]; window.pin=true
        document.querySelector('.cancel').onclick = e => {
          events.push(['cloud-cancel', e.isTrusted]); document.querySelector('.cover-panel').hidden=true
        }
        document.querySelector('.confirm').onclick = () => events.push(['submitted'])
        video.addEventListener('click', e => {
          events.push(['game-click',e.clientX,e.clientY])
          if(e.clientX>530 && e.clientX<865 && e.clientY>715 && e.clientY<775) pin=false
        })
        const draw = () => {
          ctx.fillStyle='#1c1c1c'; ctx.fillRect(0,0,1920,1080)
          ctx.fillStyle=pin?'#686868':'#ddd'
          for (const y of [364,772]) {
            ctx.beginPath(); ctx.arc(96,y,16,0,2*Math.PI); ctx.fill()
          }
          ctx.fillStyle='#171717'
          for (const y of [364,772]) ctx.fillRect(87,y-2,18,4)
          ctx.fillRect(94,355,4,18)
          if (pin) {
            ctx.fillStyle='#eee'; ctx.fillRect(410,302,1103,391)
            ctx.fillRect(530,715,340,60); ctx.fillRect(1050,715,340,60)
            ctx.font='bold 28px sans-serif';ctx.fillText('创建图钉 (15/100)',815,254)
            ctx.fillStyle='#131313';ctx.fillText('取消',675,757);ctx.fillText('确认',1190,757)
          } else if (window.drawMap) drawMap(ctx)
        }
        draw();setInterval(draw,50);video.srcObject=canvas.captureStream(20)
        await video.play()
    }""")


async def test_yolo_click_closes_empty_cover_then_verified_pin_without_submit(tmp_path):
    settings = Settings()
    if not settings.chrome_path.exists() or not (settings.runtime_dir / "ocr-config.yaml").exists():
        pytest.skip("Prepare pinned Chrome and OCR assets first")
    async with BrowserSession(
        settings.chrome_path, tmp_path / "pin", fast_game_capture=True
    ) as browser:
        await browser.context.set_offline(True)
        page = browser.page
        await load_pin(page)
        assert await editor_state(page) == "empty"
        game = VisualGame(
            TaskContext(browser, "1", print, lambda event: None, runtime_dir=settings.runtime_dir)
        )
        ctl = ControlArbiter(browser)
        ctl.ready = True
        ctl.agent_provider = AgentProfile("http://localhost", "offline", "")
        await ctl.dispatch(
            dict(type="agent_chat", tool_mode="classic", visual_window=1, text="取消创建图钉并停在地图", mode="auto_play", use_som=False)
        )
        provider = AsyncMock(kind="openai")
        provider.decide.side_effect = [
            Decision("取消图钉", "click_point", dict(x=0.365, y=0.688)),
            Decision("查看新地图"),
        ]
        result = await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
        assert "回复" in result, ctl.agent_session.messages
        events = await page.evaluate("events")
        assert len(events) == 2 and events[0] == ["cloud-cancel", True]
        assert events[1][0] == "game-click" and not await page.evaluate("pin")
        assert not await editor_state(page)
        first, second = provider.decide.await_args_list
        a = json.loads(first.kwargs["prompt"].splitlines()[-1])
        b = json.loads(second.kwargs["prompt"].splitlines()[-1])
        assert a["world_map"]["view"] == "图钉窗口" and b["world_map"]["view"] == "大地图"
        assert any(m["text"].startswith("已取消创建图钉") for m in ctl.agent_session.messages)
        assert not any(m["kind"] == "approval_request" for m in ctl.agent_session.messages)


async def test_editor_change_does_not_discard_text_or_hit_unrelated_cancel(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Prepare pinned Chrome first")
    async with BrowserSession(chrome, tmp_path / "text") as browser:
        await load_pin(browser.page)
        ctl = ControlArbiter(browser)
        ctl.ready = True
        await ctl.refresh_editor()
        assert ctl.cloud_editor == "empty"
        await browser.page.locator("input").fill("sensitive-sample")
        assert not await ctl.dispatch(dict(type="cancel_cloud_editor", expected="empty"))
        assert ctl.status()["cloud_editor"] == "filled"
        assert "sensitive-sample" not in json.dumps(ctl.status())
        assert not await dismiss_editor(browser)
        lease = await ctl.dispatch(dict(type="take"), client_id="owner")
        with pytest.raises(ValueError):
            await ctl.dispatch(
                dict(type="cancel_cloud_editor", expected="filled"), client_id="other"
            )
        assert not await ctl.dispatch(
            dict(type="down", id=lease, x=0.85, y=0.02, button="left"), client_id="owner"
        )
        await browser.page.evaluate("document.querySelector('.cover-panel').className='other'")
        assert not await dismiss_editor(browser, expected="filled")
        assert not await browser.page.evaluate("events")


async def test_console_displays_editor_to_controller_only_and_closes_it(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Prepare pinned Chrome first")
    async with BrowserSession(chrome, tmp_path / "surface") as game:
        await load_pin(game.page)
        output = tmp_path / "console"
        output.mkdir()
        async with (
            InspectionViewer(game, output, control=True, open_window=False) as viewer,
            BrowserSession(chrome, tmp_path / "client") as client,
        ):
            viewer.control.ready = True
            host = client.page
            await host.goto(viewer.console_url)
            host.set_default_timeout(10000)
            close = host.get_by_role("button", name="关闭云端输入框")
            await close.wait_for()
            assert viewer.control.cloud_editor == "empty"
            other = await client.context.new_page()
            await other.goto(viewer.readonly_url)
            await other.wait_for_function("picture.complete")
            assert not await other.locator(".editor-cover").count()
            await other.close()
            await close.click()
            await close.wait_for(state="hidden")
            await asyncio.sleep(0.1)
            assert await game.page.evaluate("events") == [["cloud-cancel", True]]
            assert await game.page.evaluate("pin")
            await game.page.evaluate("""() => {
                document.querySelector('input').value = 'not-for-preview'
                document.querySelector('.cover-panel').hidden = false
            }""")
            await host.set_viewport_size({"width": 1050, "height": 740})
            discard = host.get_by_role("button", name="放弃文字并关闭")
            await discard.wait_for()
            assert "not-for-preview" not in await host.locator("body").inner_text()
            await discard.click()
            await discard.wait_for(state="hidden")
            assert await game.page.evaluate("events") == [["cloud-cancel", True]] * 2


async def test_agent_drags_with_browser_mouse_and_measures_map_motion(tmp_path):
    """Drive a real video canvas through the agent, with no network or game account."""
    settings = Settings()
    if not settings.chrome_path.exists() or not (settings.runtime_dir / "ocr-config.yaml").exists():
        pytest.skip("Prepare pinned Chrome and OCR assets first")
    async with BrowserSession(
        settings.chrome_path, tmp_path / "pan", fast_game_capture=True
    ) as browser:
        await browser.context.set_offline(True)
        page = browser.page
        await load_pin(page)
        await page.evaluate("""() => {
            document.querySelector('.cover-panel').hidden=true
            window.pin=false
            const video=document.querySelector('video')
            let x=0,y=0,start=null
            video.onwheel=()=>events.push(['wheel'])
            video.onmousedown=e=>{start=e; events.push(['down',e.isTrusted])}
            video.onmousemove=e=>{
                if(!start || !(e.buttons & 1)) return
                x=e.clientX-start.clientX; y=e.clientY-start.clientY
                events.push(['drag',x,y])
            }
            // The final release-all sends one extra up per button, without a drag.
            video.onmouseup=e=>{
                if(start && e.button===start.button){start=null; events.push(['up',x,y])}
            }
            window.drawMap=ctx=>{
                ctx.save();ctx.translate(x,y)
                for(let i=1;i<100;i++){
                    ctx.fillStyle=i%2?'#aaa':'#555'
                    ctx.fillRect(300+i*7919%500,120+i*601%620,10+i%19,8+i%23)
                }
                for(const [r,c] of [[15,'#f8cd87'],[11,'#262626'],[7,'#f8cd87']]){
                    ctx.beginPath();ctx.arc(1152,149,r,0,2*Math.PI);ctx.fillStyle=c;ctx.fill()
                }
                ctx.restore()
            }
        }""")
        await asyncio.sleep(0.2)
        game = VisualGame(
            TaskContext(browser, "1", print, lambda event: None, runtime_dir=settings.runtime_dir)
        )
        ctl = ControlArbiter(browser)
        ctl.ready = True
        ctl.agent_provider = AgentProfile("http://localhost", "offline", "")
        await ctl.dispatch(
            dict(
                type="agent_chat", tool_mode="classic", visual_window=1,
                text="拖动地图看金色任务点，停在地图",
                mode="auto_play",
                use_som=False,
            )
        )
        provider = AsyncMock(kind="openai")
        snapshots = []

        async def decide(**request):
            snapshots.append(json.loads(request["prompt"].splitlines()[-1])["world_map"])
            if len(snapshots) == 1:
                return Decision("找传送", "scroll_to_text", {"query": "传送"})
            if len(snapshots) == 2:
                return Decision("拖动空白区域", "drag", snapshots[-1]["drag"])
            return Decision("已平移")

        provider.decide.side_effect = decide
        result = await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
        assert "回复" in result, ctl.agent_session.messages
        events = await page.evaluate("events")
        assert events[0] == ["down", True] and events.count(["down", True]) == 1
        assert not any(event[0] == "wheel" for event in events)
        assert len([event for event in events if event[0] == "drag"]) >= 12
        assert [event for event in events if event[0] == "up"] == [["up", -77, 157]]
        assert snapshots[-1]["target"][1] - snapshots[0]["target"][1] > 0.13
        results = [
            m["tool_result"] for m in ctl.agent_session.messages if m["kind"] == "tool_result"
        ]
        assert not results[0]["mutated"] and not results[0]["ok"]
        dx, dy = results[1]["data"]["map_shift"]
        assert results[1]["data"]["verified"] and -0.05 < dx < -0.03 and 0.13 < dy < 0.16
