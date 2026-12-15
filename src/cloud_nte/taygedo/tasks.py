import re

import httpx

from .client import Client, Expired, Rejected

GAME = "1289"
COMMUNITY = "2"
COINS = {"browse_post_c": "浏览", "like_post_c": "点赞", "share": "分享"}


def number(value):
    if not re.fullmatch(r"[0-9]{1,9}", str(value)):
        raise Rejected
    return int(value)


def result(message, status="succeeded"):
    return {"status": status, "message": message}


async def app_signin(client):
    data = await client.bbs("/apihub/api/signin", {"communityId": COMMUNITY}) or {}
    if data.get("already"):
        return result("今日已签到")
    return result(f"金币 +{number(data.get('goldCoin', 0))}，经验 +{number(data.get('exp', 0))}")


async def reward(client, role, day):
    items = await client.bbs("/apihub/awapi/sign/rewards", gameId=GAME, roleId=role)
    if isinstance(items, dict):
        items = items.get("items") or items.get("rewards") or items.get("list")
    item = items[day - 1]
    name = item.get("name") or item.get("itemName") or item.get("title")
    count = number(item.get("num", item.get("count", item.get("quantity", 1))))
    # Never display arbitrary server text, headers, or reflected credentials.
    if not isinstance(name, str) or not re.fullmatch(r"[一-龥·（）]{1,24}", name):
        return f"道具 ×{count}"
    if any(str(value) in name for value in client.auth.values() if value):
        return f"道具 ×{count}"
    return f"{name} ×{count}"


async def game_signin(client):
    data = await client.bbs("/usercenter/api/v2/getGameRoles", gameId=GAME)
    roles = list(
        dict.fromkeys(
            str(r["roleId"])
            for r in data["roles"]
            if str(r.get("gameId", GAME)) == GAME and r.get("roleId")
        )
    )
    client.auth["roles"] = roles
    if not roles:
        return result("未找到已绑定的异环角色", "failed")
    # The state and monthly rewards are game-wide. Use the first bound NTE role.
    state = await client.bbs("/apihub/awapi/signin/state", gameId=GAME)
    if state.get("todaySign") not in (True, False, "0", "1"):
        raise Rejected
    signed = state["todaySign"] in (True, "1")
    if not signed:
        receipt = await client.bbs("/apihub/awapi/sign", {"gameId": GAME, "roleId": roles[0]})
        signed = bool(receipt and isinstance(receipt, dict) and receipt.get("already"))
    message = "今日已签到" if signed else "异环签到成功"
    try:
        day = number(state["days"]) + int(not signed)
        if day:
            message += "，" + await reward(client, roles[0], day)
    except (Rejected, httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        message += "，奖励明细暂不可用"
    return result(message)


async def remaining(client):
    data = await client.bbs("/apihub/api/getUserTasks", gid="1")
    tasks = {
        row["taskKey"]: max(0, number(row["limitTimes"]) - number(row["completeTimes"]))
        for row in data["task_list1"]
        if row["taskKey"] in COINS
    }
    if not tasks:
        raise Rejected
    return tasks


async def coin_tasks(client):
    todo = await remaining(client)
    if not any(todo.values()):
        return result("今日金币任务已完成")
    feed = await client.bbs(
        "/bbs/api/getRecommendPostList", communityId=COMMUNITY, count="20", page="1"
    )
    posts = {
        str(p["postId"]): p
        for p in feed["posts"][:20]
        if str(p.get("communityId", COMMUNITY)) == COMMUNITY and p.get("postId")
    }
    for key, n in todo.items():
        for pid, post in posts.items():
            if not n:
                break
            if key == "browse_post_c":
                await client.bbs("/bbs/api/getPostFull", postId=pid)
            elif key == "like_post_c":
                if (post.get("selfOperation") or {}).get("liked"):
                    continue
                await client.bbs("/bbs/api/post/like", {"postId": pid})
            else:
                await client.bbs("/bbs/api/post/share", {"postId": pid, "platform": "qq"})
            n -= 1
    after = await remaining(client)
    pending = [COINS[k] for k in todo if after.get(k) != 0]
    if pending:
        return result("尚未完成：" + "、".join(pending), "failed")
    return result("、".join(COINS[k] for k in todo) + "已完成")


async def cloud_duration(client):
    data = await client.cloud()
    if data is None:
        return result("老虎登录凭据缺失或已过期，未保存密码，请重新登录", "skipped")
    gave = number(data.get("perDayFirstLoginGiveDuration") or 0)
    balance = number(data["remainedDuration"])
    return result(f"本次赠送 {gave} 分钟，剩余 {balance} 分钟")


TASKS = {fn.__name__: fn for fn in (app_signin, game_signin, coin_tasks, cloud_duration)}


async def execute(client: Client, key: str):
    try:
        return await TASKS[key](client)
    except Expired:
        return result("登录已过期，请重新登录", "failed")
    except httpx.HTTPError:
        return result("网络请求失败，请稍后检查签到状态", "failed")
    except Rejected:
        return result("服务端未确认任务完成", "failed")
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return result("接口返回格式异常", "failed")
