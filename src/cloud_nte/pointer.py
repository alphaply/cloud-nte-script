"""Send relative mouse motion to the game's visible browser input surface."""


async def relative_mouse(page, dx, dy, pulses=1):
    return await page.evaluate(
        """async ({dx,dy,pulses}) => {
          const el=document.pointerLockElement || document.getElementById('gamePlayLayer') ||
            document.getElementById('WelinkGameVideo') ||
            document.querySelector('#gameVideo video, #gameVideo canvas, #gameVideo');
          if(!el) throw new Error('No game input surface');
          const r=el.getBoundingClientRect();
          for(let i=0;i<pulses;i++){
            el.dispatchEvent(new MouseEvent('mousemove',{bubbles:true,view:window,
              clientX:r.x+r.width/2,clientY:r.y+r.height/2,movementX:dx,movementY:dy}));
            if(i+1<pulses) await new Promise(resolve=>setTimeout(resolve,32));
          }
          return {target:el.id||el.tagName,pointer_locked:document.pointerLockElement===el};
        }""", {"dx": dx, "dy": dy, "pulses": max(1, min(6, pulses))})
