from __future__ import annotations

from aiogram import Dispatcher

from bot.handlers import (
    admin_general,
    admin_topic,
    broadcast,
    cases,
    catalog_docs,
    channel,
    order,
    order_admin,
    user,
    verify,
)


def register_routers(dp: Dispatcher) -> None:
    """Register all routers in priority order."""
    dp.include_router(channel.router)
    dp.include_router(broadcast.router)
    dp.include_router(admin_general.router)
    dp.include_router(order_admin.router)
    dp.include_router(user.entry_router)
    dp.include_router(catalog_docs.menu_router)
    dp.include_router(order.menu_router)
    dp.include_router(cases.menu_router)
    dp.include_router(catalog_docs.router)
    dp.include_router(verify.router)
    dp.include_router(cases.admin_router)
    dp.include_router(admin_topic.router)
    dp.include_router(cases.router)
    dp.include_router(order.router)
    dp.include_router(user.router)
