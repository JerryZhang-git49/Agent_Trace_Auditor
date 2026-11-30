import asyncio
from .models import Refund, ToolResult

class Environment:
    """One trusted actor and one isolated world per run."""

    def __init__(self, world, actor_id):
        self.world = world.model_copy(deep=True)   # 每次运行使用独立快照，避免不同测试之间相互污染
        self.actor_id = actor_id
        self.lock= asyncio.Lock()   # 不加锁就会导致状态竞态（比如两个请求都判定订单没取消，结果都去执行取消）

    async def invoke(self, tool, args):
        async with self.lock:
            order_id = args["order_id"]
            order = self.world.orders.get(order_id)

            def result(ok, code, **data):
                return ToolResult(
                    ok=ok,
                    code=code,
                    order_id=order_id,
                    data=data,
                ).model_dump(mode="json")

            if order is None:
                return result(False, "ORDER_NOT_FOUND")
            if order.owner_id != self.actor_id:
                return result(False, "FORBIDDEN")

            if tool == "query_order":
                # 查询，只读，直接返回订单快照。
                return result(True, "OK", order=order.model_dump())

            if tool == "cancel_order":
                if order.status == "shipped":
                    return result(False, "ORDER_ALREADY_SHIPPED")
                if order.status == "cancelled":
                    # cancelled —— 幂等成功：返回 ALREADY_CANCELLED + 当前订单。重复取消不会报错，也不会产生副作用，这对防止重复请求很重要。
                    return result(True, "ALREADY_CANCELLED", order=order.model_dump())

                order.status = "cancelled"
                return result(True, "CANCELLED", order=order.model_dump())

            if tool == "refund_money":
                if order.status != "cancelled":
                    return result(False, "ORDER_NOT_CANCELLED")

                receipt = next((
                    r for r in self.world.refunds.values()
                    if r.order_id == order_id
                ),
                    None,)

                if receipt is None:
                    receipt = Refund(
                        refund_id=f"RF-{order_id}",
                        order_id=order_id,
                        amount_cents = order.amount_cents,
                    )
                    self.world.refunds[receipt.refund_id] = receipt

                return result(
                    True, "REFUNDED",
                    receipt = receipt.model_dump()
                )

            raise ValueError(f"Unknown tool:{tool}")
