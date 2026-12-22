"""
Membership Card Router - 会员卡模块路由

包含：
- 产品管理（CRUD）
- 会员卡管理（发放、查询、冻结、解冻）
- 消费流水查询
- 冻结记录查询
"""

import logging

from fastapi import APIRouter, Body, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.exceptions import BusinessException, ValidationException
from app.core.rbac import require_roles
from app.core.response import success
from app.deps.auth import get_current_user, get_redis_client
from app.modules.booking.router import booking_service
from app.modules.membership.schemas import (
    MembershipCardBatchCancelRequest,
    MembershipCardBatchDeleteRequest,
    MembershipCardCancelRequest,
    MembershipCardCreate,
    MembershipCardExtendRequest,
    MembershipCardFreezeRequest,
    MembershipCardProductBatchDeleteRequest,
    MembershipCardProductCreate,
    MembershipCardProductResponse,
    MembershipCardProductUpdate,
    MembershipCardResponse,
    MembershipCardTransactionResponse,
)
from app.modules.membership.service import membership_card_service

router = APIRouter(prefix="/membership", tags=["会员卡管理"])

logger = logging.getLogger(__name__)


# ============================================================
# 产品管理
# ============================================================


@router.post("/products", response_model=dict, status_code=201, summary="创建会员卡产品")
@require_roles("admin", "super_admin")
async def create_product(
    data: MembershipCardProductCreate = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """创建会员卡产品"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.create_product(db, data, tenant_id)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardProductResponse.model_validate(result), msg="产品创建成功")


@router.get("/products", response_model=dict, summary="获取产品列表")
async def list_products(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    status: int | None = Query(None, description="状态：0下架/1上架（不传表示全部）"),
    card_type: str | None = Query(None),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """获取产品列表"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.list_products(
        db,
        tenant_id,
        status=status,
        card_type=card_type,
        page=page,
        page_size=page_size,
    )
    # Convert ORM models to Pydantic schemas
    items = [MembershipCardProductResponse.model_validate(p) for p in result["items"]]
    result["items"] = items
    return success(data=result)


@router.get("/products/{product_id}", response_model=dict, summary="获取产品详情")
async def get_product(
    product_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """获取产品详情"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.get_product(db, product_id, tenant_id)
    return success(data=MembershipCardProductResponse.model_validate(result))


@router.put("/products/{product_id}", response_model=dict, summary="更新产品")
@require_roles("admin", "super_admin")
async def update_product(
    product_id: int = Path(...),
    data: MembershipCardProductUpdate = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """更新产品"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.update_product(db, product_id, tenant_id, data)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardProductResponse.model_validate(result), msg="产品更新成功")


@router.delete("/products/{product_id}", response_model=dict, summary="删除产品")
@require_roles("admin", "super_admin")
async def delete_product(
    product_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """删除产品（软删除：设置 deleted_at）"""
    tenant_id = current_user.get("tenant_id")
    await membership_card_service.delete_product(db, product_id, tenant_id)
    await db.commit()
    return success(msg="产品已删除")


@router.post("/products/batch-delete", response_model=dict, summary="批量删除产品")
@require_roles("admin", "super_admin")
async def batch_delete_products(
    data: MembershipCardProductBatchDeleteRequest = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """批量删除产品（软删除：设置 deleted_at）"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.batch_delete_products(db, data.product_ids, tenant_id)
    await db.commit()
    return success(data=result, msg=f"成功删除 {result['success_count']} 个产品")


@router.get("/products/recycle-bin", response_model=dict, summary="回收站列表")
@require_roles("admin", "super_admin")
async def list_deleted_products(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """获取回收站中的产品列表"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.list_deleted_products(
        db,
        tenant_id,
        page=page,
        page_size=page_size,
    )
    items = [MembershipCardProductResponse.model_validate(p) for p in result["items"]]
    result["items"] = items
    return success(data=result)


@router.post("/products/{product_id}/restore", response_model=dict, summary="恢复产品")
@require_roles("admin", "super_admin")
async def restore_product(
    product_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """从回收站恢复产品"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.restore_product(db, product_id, tenant_id)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardProductResponse.model_validate(result), msg="产品已恢复")


# ============================================================
# 会员卡管理
# ============================================================


@router.post("/cards", response_model=dict, status_code=201, summary="发放会员卡")
@require_roles("admin", "super_admin")
async def issue_card(
    data: MembershipCardCreate = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """发放会员卡

    - 默认不允许重复发卡（allow_duplicate=False）
    - 如果学员已有同产品的有效卡，返回 409 Conflict
    - 续卡场景请设置 allow_duplicate=true
    """
    logger.info(
        f"📥 收到发卡请求: student_id={data.student_id}, product_id={data.product_id}, allow_duplicate={data.allow_duplicate}"
    )

    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.issue_card(
        db, data, tenant_id, operator_id, allow_duplicate=data.allow_duplicate
    )
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡发放成功")


@router.get("/cards", response_model=dict, summary="获取会员卡列表")
async def list_cards(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    student_id: int | None = Query(None),
    product_id: int | None = Query(None),
    card_type: str | None = Query(None),
    status: str | None = Query(None, description="状态筛选（多选，逗号分隔：0,1,2,3）"),
    keyword: str | None = Query(None),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
    redis_client=Depends(get_redis_client),
):
    """获取会员卡列表（admin 可查全租户；学员仅本人卡）"""
    tenant_id = current_user.get("tenant_id")
    # 解析多选状态：将逗号分隔的字符串转为整数列表
    status_list: list[int] | None = None
    if status:
        try:
            status_list = [int(s.strip()) for s in status.split(",") if s.strip()]
        except ValueError:
            status_list = None

    result = await membership_card_service.list_cards_for_requester(
        db,
        tenant_id,
        requester_user_id=current_user.get("user_id"),
        redis_client=redis_client,
        student_id=student_id,
        product_id=product_id,
        card_type=card_type,
        status=status_list,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    # items 已经是 dict 格式，直接用 Pydantic 转换
    items = [MembershipCardResponse.model_validate(c) for c in result["items"]]
    result["items"] = items
    return success(data=result)


@router.get("/my-cards", response_model=dict, summary="获取我的会员卡（学员端）")
async def get_my_cards(
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """获取当前学员的所有会员卡（学员端专用，包含已过期、已作废）"""
    tenant_id = current_user.get("tenant_id")
    student_id = current_user.get("user_id")
    result = await membership_card_service.get_student_all_cards(db, student_id, tenant_id)
    items = [MembershipCardResponse.model_validate(c) for c in result]
    return success(data=items)


@router.get(
    "/recommend-card",
    response_model=dict,
    summary="获取排期推荐会员卡（学员端）",
)
async def recommend_card(
    schedule_id: int = Query(..., ge=1, description="排期ID"),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """按排期返回当前学员的可用会员卡（D6 排序）与推荐卡 id。只读。"""
    tenant_id = current_user.get("tenant_id")
    student_id = current_user.get("user_id")
    result = await membership_card_service.recommend_card_for_schedule(
        db, student_id, tenant_id, schedule_id
    )
    return success(data=result)


@router.get("/cards/{card_id}", response_model=dict, summary="获取会员卡详情")
async def get_card(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
    redis_client=Depends(get_redis_client),
):
    """获取会员卡详情（admin 可查本租户任意卡；学员仅本人卡）"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.get_card_for_requester(
        db,
        card_id,
        tenant_id,
        current_user.get("user_id"),
        redis_client=redis_client,
    )
    return success(data=MembershipCardResponse.model_validate(result))


@router.get(
    "/cards/{card_id}/affected-bookings",
    response_model=dict,
    summary="查询会员卡的受影响预约（F6.7）",
)
async def get_card_affected_bookings(
    card_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量（上限100）"),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
    redis_client=Depends(get_redis_client),
):
    """查询会员卡失效时的受影响预约（admin 查本租户任意卡；学员仅本人卡）。

    混合角色端点：不挂角色装饰器，归属校验在 Service 层强制
    （BookingService.get_affected_bookings_by_card）。只读，不开事务。
    """
    result = await booking_service.get_affected_bookings_by_card(
        db,
        card_id=card_id,
        tenant_id=current_user.get("tenant_id"),
        requester_user_id=current_user.get("user_id"),
        redis_client=redis_client,
        page=page,
        page_size=page_size,
    )
    return success(data=result)


@router.post("/cards/{card_id}/freeze", response_model=dict, summary="冻结会员卡")
@require_roles("admin", "super_admin")
async def freeze_card(
    card_id: int = Path(...),
    data: MembershipCardFreezeRequest = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """冻结会员卡"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.freeze_card(
        db, card_id, tenant_id, data.reason, operator_id, data.freeze_days, data.auto_unfreeze
    )
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已冻结")


@router.get("/cards/{card_id}/conflict-check", response_model=dict, summary="检查会员卡是否存在冲突")
@require_roles("admin", "super_admin")
async def check_card_conflict(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """检查会员卡是否存在同课程类型的时间冲突"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.check_card_conflict(db, card_id, tenant_id)
    return success(data=result)


@router.post("/cards/{card_id}/admin-unfreeze", response_model=dict, summary="管理员解冻会员卡（支持冲突处理）")
@require_roles("admin", "super_admin")
async def admin_unfreeze_card(
    card_id: int = Path(...),
    data: dict = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """管理员解冻会员卡（支持多种冲突处理方式）"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")

    action = data.get("action", "force_unfreeze")
    conflict_card_ids = data.get("conflict_card_ids", [])
    remark = data.get("remark", "")

    if action == "force_unfreeze":
        # 强制解冻（允许冲突）
        result = await membership_card_service.admin_force_unfreeze_card(
            db, card_id, tenant_id, operator_id, force=True, remark=remark
        )
        await db.commit()
        await db.refresh(result)
        return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已强制解冻")

    elif action == "unfreeze_and_cancel":
        # 解冻并作废冲突卡
        if not conflict_card_ids:
            raise ValidationException("请指定要作废的冲突卡ID")
        cancel_reason = remark or "解冻冲突卡自动作废"
        result = await membership_card_service.unfreeze_and_cancel_conflicts(
            db, card_id, tenant_id, operator_id, conflict_card_ids, cancel_reason
        )
        await db.commit()
        await db.refresh(result["unfrozen_card"])
        return success(
            data=result,
            msg=f"解冻成功，已作废{result['success_count']}张冲突卡"
        )

    elif action == "unfreeze_and_freeze":
        # 解冻并冻结冲突卡
        if not conflict_card_ids:
            raise ValidationException("请指定要冻结的冲突卡ID")
        freeze_reason = remark or "解冻冲突卡自动冻结"
        freeze_days = data.get("freeze_days", 365)
        result = await membership_card_service.unfreeze_and_freeze_conflicts(
            db, card_id, tenant_id, operator_id, conflict_card_ids, freeze_reason, freeze_days
        )
        await db.commit()
        await db.refresh(result["unfrozen_card"])
        return success(
            data=result,
            msg=f"解冻成功，已冻结{result['success_count']}张冲突卡"
        )

    else:
        raise ValidationException(f"不支持的操作类型：{action}")


@router.post("/cards/{card_id}/unfreeze", response_model=dict, summary="解冻会员卡")
@require_roles("admin", "super_admin")
async def unfreeze_card(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """解冻会员卡"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.unfreeze_card(db, card_id, tenant_id, operator_id)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已解冻")


@router.post("/cards/{card_id}/extend", response_model=dict, summary="延长会员卡有效期")
@require_roles("admin", "super_admin")
async def extend_card(
    card_id: int = Path(...),
    data: MembershipCardExtendRequest = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """延长会员卡有效期（付费延期）"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.extend_card(
        db, card_id, tenant_id, data.extend_days, operator_id, data.remark or "付费延期"
    )
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="有效期已延长")


@router.post("/cards/{card_id}/activate", response_model=dict, summary="激活会员卡（学员端）")
@require_roles("student")
async def activate_card(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """学员主动激活待激活的会员卡"""
    tenant_id = current_user.get("tenant_id")
    student_id = current_user.get("user_id")
    result = await membership_card_service.activate_card(db, card_id, tenant_id, student_id)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已激活")


@router.post("/cards/{card_id}/student-unfreeze", response_model=dict, summary="学员提前解冻会员卡")
@require_roles("student")
async def student_unfreeze_card(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """学员提前解冻已到期的冻结会员卡"""
    tenant_id = current_user.get("tenant_id")
    student_id = current_user.get("user_id")
    result = await membership_card_service.student_unfreeze_card(db, card_id, tenant_id, student_id)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已解冻")


@router.post("/cards/{card_id}/admin-activate", response_model=dict, summary="管理员激活会员卡")
@require_roles("admin", "super_admin")
async def admin_activate_card(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """管理员手动激活待激活的会员卡"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.admin_activate_card(db, card_id, tenant_id, operator_id)
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已激活")


@router.post("/cards/{card_id}/cancel", response_model=dict, summary="作废会员卡")
@require_roles("admin", "super_admin")
async def cancel_card(
    card_id: int = Path(...),
    data: MembershipCardCancelRequest = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """作废会员卡（管理员操作）"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.cancel_card(
        db, card_id, tenant_id, data.reason, operator_id
    )
    await db.commit()
    await db.refresh(result)
    return success(data=MembershipCardResponse.model_validate(result), msg="会员卡已作废")


@router.post("/cards/batch-cancel", response_model=dict, summary="批量作废会员卡")
@require_roles("admin", "super_admin")
async def batch_cancel_cards(
    data: MembershipCardBatchCancelRequest = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """批量作废会员卡（管理员操作）"""
    tenant_id = current_user.get("tenant_id")
    operator_id = current_user.get("user_id")
    result = await membership_card_service.batch_cancel_cards(
        db, data.card_ids, tenant_id, data.reason, operator_id
    )
    await db.commit()
    return success(data=result, msg=f"成功作废 {result['success_count']} 张会员卡")


@router.delete("/cards/{card_id}", response_model=dict, summary="删除已作废会员卡（软删除）")
@require_roles("admin", "super_admin")
async def delete_cancelled_card(
    card_id: int = Path(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """删除已作废的会员卡（仅打删除标记，不物理删除）

    保留消费流水、冻结记录与历史预约/订单的溯源；删除后不再出现在列表与学员端。
    非作废状态的卡不允许删除（400）。
    """
    tenant_id: int = current_user["tenant_id"]
    operator_id: int = current_user["user_id"]
    result = await membership_card_service.delete_cancelled_cards(
        db, [card_id], tenant_id, operator_id
    )
    if result["failed_count"]:
        # 不把 service 的内部错误文本回传客户端（可能含表名/约束名等细节），只给通用原因
        logger.error(
            "删除已作废会员卡失败: card_id=%s detail=%s",
            card_id,
            result["failed_cards"][0].get("error"),
        )
        raise BusinessException("该会员卡当前状态不允许删除", code=400)
    await db.commit()
    return success(data={"card_id": card_id}, msg="会员卡已删除")


@router.post("/cards/batch-delete", response_model=dict, summary="批量删除已作废会员卡（软删除）")
@require_roles("admin", "super_admin")
async def batch_delete_cards(
    data: MembershipCardBatchDeleteRequest = Body(...),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
):
    """批量删除已作废的会员卡（软删除，逐张校验状态）"""
    tenant_id: int = current_user["tenant_id"]
    operator_id: int = current_user["user_id"]
    result = await membership_card_service.delete_cancelled_cards(
        db, data.card_ids, tenant_id, operator_id, data.reason
    )
    await db.commit()
    return success(data=result, msg=f"成功删除 {result['success_count']} 张会员卡")


# ============================================================
# 消费流水
# ============================================================


@router.get("/transactions", response_model=dict, summary="获取消费流水列表")
async def list_transactions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    card_id: int | None = Query(None),
    operation_type: str | None = Query(None),
    db: AsyncSession = Depends(get_session),
    current_user: dict = Depends(get_current_user),
    redis_client=Depends(get_redis_client),
):
    """获取消费流水列表（admin 可查全租户；学员仅本人卡流水）"""
    tenant_id = current_user.get("tenant_id")
    result = await membership_card_service.list_transactions_for_requester(
        db,
        tenant_id,
        requester_user_id=current_user.get("user_id"),
        redis_client=redis_client,
        card_id=card_id,
        operation_type=operation_type,
        page=page,
        page_size=page_size,
    )
    items = [MembershipCardTransactionResponse.model_validate(t) for t in result["items"]]
    result["items"] = items
    return success(data=result)
