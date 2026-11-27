"""Run the real Agent/driver HTTP acceptance flow against a fresh isolated Demo."""

import argparse
import io
import json
import os
import re
from datetime import datetime, timedelta
from getpass import getpass
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from PIL import Image, ImageDraw


ADMIN = "agent-demo-admin"
DRIVERS = ("agent-demo-driver-1", "agent-demo-driver-2", "agent-demo-driver-3")
STORES = ("湘潭演示门店", "株洲演示门店", "岳阳演示门店")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    require(response.is_success, f"{method} {path} → {response.status_code}: {response.text[:300]}")
    return response.json()


def login(client, path, username, password):
    token = request(client, "POST", path, json={"username": username, "password": password})
    return {"Authorization": f"Bearer {token['access_token']}"}


def agent_turn(client, conversation, prompt):
    with client.stream("POST", conversation + "/stream", json={"message": prompt},
                       headers={"Idempotency-Key": uuid4().hex}) as stream:
        require(stream.is_success, f"SSE HTTP {stream.status_code}")
        events = [json.loads(line[6:]) for line in stream.iter_lines() if line.startswith("data: ")]
    kinds = [event["event_type"] for event in events]
    require([event["sequence"] for event in events] == list(range(1, len(events) + 1)), "SSE 事件顺序异常")
    require(kinds and kinds[-1] == "message_complete", f"Agent 未正常完成：{kinds}")
    return events[-1], "approval_required" in kinds


def agent_action(client, conversation, prompt, tool):
    event, approval = agent_turn(client, conversation, prompt)
    require(approval, f"{tool} 未返回审批卡片")
    detail = request(client, "GET", conversation, params={"message_limit": 10})
    matches = [action for action in detail["pending_actions"]
               if action["status"] == "PENDING" and action["tool_name"] == tool]
    require(len(matches) == 1, f"{tool} 审批数量异常")
    return matches[0], event["trace_id"]


def agent_read(client, conversation, prompt, tools, expected_ids=()):
    event, approval = agent_turn(client, conversation, prompt)
    execution = event["payload"]["execution"]
    require(not approval and execution["status"] == "COMPLETED", "只读查询状态异常")
    require(any(row["node"] == "tools" and row["tool"] in tools and row["status"] == "SUCCEEDED"
                for row in execution["events"]), "只读查询未成功调用业务工具")
    answer = event["payload"]["content"]
    require(all(re.search(rf"(?<!\d){row_id}(?!\d)", answer) for row_id in expected_ids), "助手回答缺少实际业务编号")
    return event["trace_id"], answer


def mysql_reader():
    from sqlalchemy import create_engine, make_url, text

    url = make_url(os.environ["DATABASE_URL"])
    require(url.get_backend_name() == "mysql" and url.host == "mysql" and url.username == "demoapp"
            and re.fullmatch(r"logistics_agent_demo_[0-9a-f]{12}", url.database or "")
            and url.database == os.getenv("AGENT_DEMO_DATABASE"), "数据库不是当前隔离 Demo")
    engine = create_engine(url)

    def read(statement, **params):
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(statement), params)]

    [(database, version)] = read("SELECT DATABASE(), VERSION()")
    require(database == url.database and version.startswith("8.4."), "MySQL 实例或版本校验失败")
    require(read("SELECT version_num FROM alembic_version") == [("20261119_31",)], "MySQL 迁移版本错误")
    return read


def confirm(client, conversation, action):
    path = conversation + f"/pending-actions/{action['id']}/confirm"
    result = request(client, "POST", path)
    require(result["action"]["status"] == "EXECUTED", "审批没有提交业务状态")
    require(client.post(path).is_error, "重复确认未被拒绝")
    return result["result"]


def run(url, password, read=None):
    business_date = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    day, tomorrow = (business_date.isoformat(), (business_date + timedelta(days=1)).isoformat())
    with httpx.Client(base_url=url, timeout=135, trust_env=False) as admin, httpx.Client(
        base_url=url, timeout=30, trust_env=False,
    ) as driver:
        admin.headers.update(login(admin, "/api/v1/auth/login", ADMIN, password))
        driver_tokens = {name: login(driver, "/api/driver/auth/login", name, password) for name in DRIVERS}
        require(not request(admin, "GET", "/api/v1/delivery-demands", params={"date": day}),
                "当天存在业务需求，验收需要刚初始化的独立 Demo")
        conversation_id = request(admin, "POST", "/api/v1/agent/conversations")["id"]
        conversation = f"/api/v1/agent/conversations/{conversation_id}"
        instructions = "；".join(f"{store}：{weight} 公斤" for store, weight in zip(STORES, (80, 100, 120)))
        require(not request(admin, "GET", "/api/v1/delivery-demands", params={"date": tomorrow}), "明天已存在验收数据")
        clarification, approval = agent_turn(admin, conversation, "帮我创建三条配送需求，分别配送到指定门店，明天下午前完成。")
        require(not approval and clarification["payload"]["execution"]["status"] == "CLARIFICATION",
                "缺失门店或公斤数时没有澄清")
        require(not request(admin, "GET", "/api/v1/delivery-demands", params={"date": tomorrow}), "澄清前发生需求写入")
        next_day_action, _ = agent_action(admin, conversation, instructions, "create_delivery_demands")
        tomorrow_ids = confirm(admin, conversation, next_day_action)["delivery_demand_ids"]
        require(len(set(tomorrow_ids)) == 3 and all(request(admin, "GET", f"/api/v1/delivery-demands/{row_id}")["date"] == tomorrow
                for row_id in tomorrow_ids), "澄清后的需求日期或编号错误")
        query_trace, _ = agent_read(admin, conversation, "查询刚才创建的配送需求。",
                                    {"get_delivery_demand", "list_delivery_demands"}, tomorrow_ids)
        if read:
            require(set(read("SELECT id, status FROM delivery_demands WHERE date=:day", day=tomorrow))
                    == {(row_id, "PENDING") for row_id in tomorrow_ids}, "MySQL 明日需求与助手回执不一致")
        action, create_trace = agent_action(
            admin, conversation,
            f"请从长沙仓库一次创建三条 {day} 下午的配送需求。数量分别为{instructions}。优先级均为普通。",
            "create_delivery_demands",
        )
        require(not request(admin, "GET", "/api/v1/delivery-demands", params={"date": day}), "审批前发生需求写入")
        created = confirm(admin, conversation, action)
        demand_ids = created["delivery_demand_ids"]
        demands = [request(admin, "GET", f"/api/v1/delivery-demands/{demand_id}") for demand_id in demand_ids]
        require(len(set(demand_ids)) == 3 and all(d["status"] == "PENDING" and d["date"] == day for d in demands),
                "持久化需求与回执不一致")
        if read:
            require(set(read("SELECT id, status FROM delivery_demands WHERE date=:day", day=day))
                    == {(row_id, "PENDING") for row_id in demand_ids}, "MySQL 今日需求与助手回执不一致")

        draft, draft_trace = agent_action(
            admin, conversation, "为今天所有待调度需求生成派车方案草稿。",
            "generate_dispatch_draft",
        )
        if read:
            require(not read("SELECT id FROM dispatch_plans WHERE delivery_date=:day", day=day), "确认前产生了方案")
        plan_id = confirm(admin, conversation, draft)["plan_id"]
        plan_path = f"/api/v1/dispatch-plans/{plan_id}"
        plan = request(admin, "GET", plan_path)
        require(plan["status"] == "DRAFT" and plan["source"] == "AGENT", "草稿来源或状态错误")
        require({stop["delivery_demand_id"] for order in plan["orders"] for stop in order["details"]} == set(demand_ids),
                "草稿分配与需求编号不一致")
        detail_trace, _ = agent_read(admin, conversation, "查看刚才的派车方案。", {"get_dispatch_plan_detail"}, [plan_id])
        require(admin.post(plan_path + "/publish").status_code == 409, "普通发布入口未拦截 Agent 草稿")
        if read:
            require(read("SELECT status FROM dispatch_plans WHERE id=:id", id=plan_id) == [("DRAFT",)], "MySQL 草稿状态错误")
            require(set(read("SELECT id, status FROM delivery_demands WHERE date=:day", day=day))
                    == {(row_id, "PLANNED") for row_id in demand_ids}, "MySQL 草稿需求状态错误")
        for token in driver_tokens.values():
            before = request(driver, "GET", "/api/driver/tasks/today", headers=token)
            require(all(row["plan_id"] != plan_id for row in before), "司机看到了草稿任务")

        publish, publish_trace = agent_action(
            admin, conversation, f"方案 #{plan_id} 没有问题，请申请正式发布派车方案 #{plan_id}。",
            "publish_dispatch_plan",
        )
        require(request(admin, "GET", plan_path)["status"] == "DRAFT", "第二次确认前发布")
        require(confirm(admin, conversation, publish)["status"] == "PUBLISHED", "发布回执异常")
        plan = request(admin, "GET", plan_path)
        require(plan["status"] == "PUBLISHED", "数据库方案未发布")
        if read:
            require(read("SELECT status FROM dispatch_plans WHERE id=:id", id=plan_id) == [("PUBLISHED",)], "MySQL 方案未发布")
            require(set(read("SELECT id, status FROM delivery_demands WHERE date=:day", day=day))
                    == {(row_id, "PUBLISHED") for row_id in demand_ids}, "MySQL 发布需求状态错误")

        order = plan["orders"][0]
        driver.headers.update(driver_tokens[order["driver_username"]])
        other = next(token for name, token in driver_tokens.items() if name != order["driver_username"])
        task_path = f"/api/driver/tasks/{order['id']}"
        require(driver.get(task_path, headers=other).status_code == 404, "司机归属隔离失败")
        today = request(driver, "GET", "/api/driver/tasks/today")
        require(any(row["id"] == order["id"] for row in today), "发布任务未同步")
        detail = request(driver, "GET", task_path)
        require(detail["origin"] and detail["coordinate_source"] == "DEMO_PRESET"
                and all(stop["latitude"] and stop["longitude"] for stop in detail["stops"]), "地图坐标或来源缺失")
        started = request(driver, "POST", task_path + "/start")
        require(started["status"] == "DELIVERING", "司机任务未进入配送中")
        if read:
            require(read("SELECT DISTINCT d.status FROM delivery_demands d JOIN dispatch_order_details s "
                         "ON s.delivery_demand_id=d.id WHERE s.dispatch_order_id=:id", id=order["id"])
                    == [("DELIVERING",)], "MySQL 任务未进入配送中")
        location = {key: f"{float(detail['origin'][key]):.6f}" for key in ("latitude", "longitude")}
        require(driver.put(task_path + "/location", json=location, headers=other).status_code == 404, "跨司机位置写入未隔离")
        request(driver, "PUT", task_path + "/location", json=location)
        if read:
            require(read("SELECT COUNT(*) FROM dispatch_orders WHERE id=:id AND driver_location_at IS NOT NULL", id=order["id"])
                    == [(1,)], "MySQL 未保存司机共享位置")
        stop = detail["stops"][0]
        stop_path = task_path + f"/stops/{stop['id']}"
        arrived = request(driver, "POST", stop_path + "/arrive", headers={"Idempotency-Key": uuid4().hex})
        require(arrived["delivery_status"] == "ARRIVED" and arrived["arrived_at"], "到店状态异常")
        if read:
            require(read("SELECT delivery_status FROM dispatch_order_details WHERE id=:id AND arrived_at IS NOT NULL", id=stop["id"])
                    == [("ARRIVED",)], "MySQL 未保存到店状态")
        remark = "隔离演示环境自动验收回单"
        signed = request(driver, "POST", stop_path + "/sign",
                         json={"receiver_name": "演示验收员", "remark": remark},
                         headers={"Idempotency-Key": uuid4().hex})
        require(signed["delivery_status"] == "SIGNED" and signed["signed_at"], "签收状态异常")
        if read:
            require(read("SELECT delivery_status FROM dispatch_order_details WHERE id=:id AND signed_at IS NOT NULL", id=stop["id"])
                    == [("SIGNED",)], "MySQL 未保存签收状态")
        image = Image.new("RGB", (420, 140), "white")
        ImageDraw.Draw(image).text((15, 15), f"DEMO RECEIPT plan={plan_id} stop={stop['id']}", fill="black")
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        files = {"file": ("demo-receipt.png", buffer.getvalue(), "image/png")}
        proof_headers = {"Idempotency-Key": uuid4().hex}
        proof = request(driver, "POST", stop_path + "/proofs", files=files, headers=proof_headers)
        require(request(driver, "POST", stop_path + "/proofs", files=files, headers=proof_headers)["id"] == proof["id"],
                "重复上传返回了不同回单")
        if read:
            require(read("SELECT id FROM delivery_proofs WHERE dispatch_order_detail_id=:id", id=stop["id"])
                    == [(proof["id"],)], "MySQL 回单关联或幂等失败")
        response = admin.get(proof["url"])
        require(response.is_success and response.headers.get("content-type", "").startswith("image/"),
                "管理后台无法下载已上传回单")
        final_plan = request(admin, "GET", plan_path)
        final_stop = next(row for task in final_plan["orders"] for row in task["details"] if row["id"] == stop["id"])
        require(final_stop["delivery_status"] == "SIGNED" and final_stop["arrived_at"] and final_stop["signed_at"]
                and final_stop["driver_remark"] == remark
                and any(row["id"] == proof["id"] for row in final_stop["proofs"]), "后台验收字段与司机操作不一致")
        require(request(driver, "POST", task_path + "/complete")["status"] == "COMPLETED", "司机任务未完成")
        if read:
            require(read("SELECT status FROM delivery_demands WHERE id=:id", id=stop["delivery_demand_id"])
                    == [("COMPLETED",)], "MySQL 未保存任务完成状态")
        execution_trace, answer = agent_read(admin, conversation, "帮我检查今天的配送执行情况，核对签收、回单和异常。",
                                             {"get_dispatch_plan_detail"}, [plan_id])
        require("签收" in answer and "回单" in answer, "配送执行回答缺少签收或回单")
        audit = request(admin, "GET", "/api/v1/audit-logs", params={"action": "AGENT_PLAN_CONFIRMED_PUBLISHED"})
        require(any(row["object_id"] == plan_id for row in audit), "没有可核验的发布审计")
        runs = request(admin, "GET", conversation + "/executions")
        tools = {event["tool"] for item in runs for event in item["events"] if event["node"] == "execute"}
        require({"create_delivery_demands", "generate_dispatch_draft", "publish_dispatch_plan"} <= tools,
                "历史 Agent 执行链路缺少业务确认事件")
        require(all(row["model_calls"] and any(call["model"] for call in row["model_calls"]) for row in runs),
                "运行追踪缺少真实模型调用信息")
        return {"status": "MYSQL_HTTP_FLOW_PASS" if read else "HTTP_FLOW_PASS", "conversation": conversation_id,
                "tomorrow_demands": tomorrow_ids, "demands": demand_ids, "plan": plan_id,
                "task": order["id"], "stop": stop["id"], "proof": proof["id"],
                "traces": [query_trace, create_trace, draft_trace, detail_trace, publish_trace, execution_trace],
                "runs": [row["execution_id"] for row in runs]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--mysql", action="store_true", help="容器内隔离 Demo 执行并直接核验 MySQL")
    args = parser.parse_args()
    require(urlsplit(args.url).hostname in {"127.0.0.1", "localhost"}, "验收脚本只接收本机隔离 Demo")
    read = mysql_reader() if args.mysql else None
    password = os.getenv("AGENT_DEMO_PASSWORD") if args.mysql else getpass("Demo 登录密码: ")
    require(password, "缺少 Demo 登录密码")
    print(json.dumps(run(args.url, password, read), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
