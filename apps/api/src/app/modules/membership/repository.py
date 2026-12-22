"""
Membership Card Repository - 会员卡数据访问层

提供会员卡相关的数据库操作，继承 TenantAwareRepository 实现自动多租户隔离。
"""

from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_repository import TenantAwareRepository
from app.modules.membership.models import (
    CardStatus,
    MembershipCard,
    MembershipCardFreeze,
    MembershipCardProduct,
    MembershipCardTransaction,
    ProductStatus,
)


class MembershipCardProductRepository(TenantAwareRepository[MembershipCardProduct]):
    """会员卡产品数据访问层"""

    model_class = MembershipCardProduct

    async def list_products(
        self,
        db: AsyncSession,
        *,
        status: int | None = None,
        card_type: str | None = None,
        include_deleted: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[MembershipCardProduct], int]:
        """获取产品列表（默认显示上架和下架的产品，过滤已删除的）"""
        base_query = select(MembershipCardProduct)
        count_query = select(func.count()).select_from(MembershipCardProduct)

        # 默认过滤已删除的数据
        if not include_deleted:
            base_query = base_query.where(MembershipCardProduct.deleted_at.is_(None))
            count_query = count_query.where(MembershipCardProduct.deleted_at.is_(None))

        if status is not None:
            base_query = base_query.where(MembershipCardProduct.status == status)
            count_query = count_query.where(MembershipCardProduct.status == status)

        if card_type is not None:
            base_query = base_query.where(MembershipCardProduct.card_type == card_type)
            count_query = count_query.where(MembershipCardProduct.card_type == card_type)

        from app.core.tenant_context import require_tenant_id

        tenant_id = require_tenant_id()
        base_query = base_query.where(MembershipCardProduct.tenant_id == tenant_id)
        count_query = count_query.where(MembershipCardProduct.tenant_id == tenant_id)

        base_query = base_query.order_by(MembershipCardProduct.sort_order.asc())

        offset_val = (page - 1) * page_size
        base_query = base_query.offset(offset_val).limit(page_size)

        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        result = await db.execute(base_query)
        items = list(result.scalars().all())

        return items, total

    async def list_deleted_products(
        self,
        db: AsyncSession,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[MembershipCardProduct], int]:
        """获取回收站中的产品列表（已删除）"""
        base_query = select(MembershipCardProduct).where(
            MembershipCardProduct.deleted_at.isnot(None)
        )
        count_query = (
            select(func.count())
            .select_from(MembershipCardProduct)
            .where(MembershipCardProduct.deleted_at.isnot(None))
        )

        from app.core.tenant_context import require_tenant_id

        tenant_id = require_tenant_id()
        base_query = base_query.where(MembershipCardProduct.tenant_id == tenant_id)
        count_query = count_query.where(MembershipCardProduct.tenant_id == tenant_id)

        base_query = base_query.order_by(MembershipCardProduct.deleted_at.desc())

        offset_val = (page - 1) * page_size
        base_query = base_query.offset(offset_val).limit(page_size)

        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        result = await db.execute(base_query)
        items = list(result.scalars().all())

        return items, total

    async def restore_product(
        self,
        db: AsyncSession,
        product_id: int,
    ) -> MembershipCardProduct | None:
        """恢复已删除的产品"""
        result = await db.execute(
            select(MembershipCardProduct).where(
                MembershipCardProduct.id == product_id,
                MembershipCardProduct.deleted_at.isnot(None),
            )
        )
        product = result.scalar_one_or_none()
        if product:
            product.deleted_at = None
            product.status = ProductStatus.OFFLINE.value  # 恢复后默认为下架状态
            await db.flush()
        return product


class MembershipCardRepository(TenantAwareRepository[MembershipCard]):
    """会员卡数据访问层"""

    model_class = MembershipCard

    async def get_all_cards_by_student(
        self,
        db: AsyncSession,
        student_id: int,
        tenant_id: int,
    ) -> list[dict]:
        """获取学员的所有会员卡（包含已过期、已作废）"""
        from app.modules.membership.models import MembershipCardProduct
        from app.modules.user.models import User

        query = (
            select(
                MembershipCard,
                User.nickname.label("student_nickname"),
                User.phone.label("student_phone"),
                MembershipCardProduct.name.label("product_name"),
            )
            .outerjoin(User, MembershipCard.student_id == User.id)
            .outerjoin(MembershipCardProduct, MembershipCard.product_id == MembershipCardProduct.id)
            .where(
                MembershipCard.student_id == student_id,
                MembershipCard.tenant_id == tenant_id,
                MembershipCard.deleted_at.is_(None),
            )
            .order_by(MembershipCard.status.asc(), MembershipCard.expire_at.asc())
        )

        result = await db.execute(query)
        rows = result.all()

        cards = []
        for row in rows:
            card = row[0]
            card_dict = {
                "id": card.id,
                "public_id": card.public_id,
                "card_no": card.card_no,
                "student_id": card.student_id,
                "product_id": card.product_id,
                "card_type": card.card_type,
                "total_credits": card.total_credits,
                "used_credits": card.used_credits,
                "remaining_credits": (card.total_credits or 0) - card.used_credits
                if card.total_credits is not None
                else None,
                "valid_from": card.valid_from,
                "expire_at": card.expire_at,
                "applicable_course_ids": card.applicable_course_ids,
                "applicable_course_type_code": card.applicable_course_type_code,
                "max_weekly_usage": card.max_weekly_usage,
                "status": card.status,
                "frozen_at": card.frozen_at,
                "frozen_until": card.frozen_until,
                "frozen_reason": card.frozen_reason,
                "cancelled_at": card.cancelled_at,
                "cancelled_reason": card.cancelled_reason,
                "created_at": card.created_at,
                "updated_at": card.updated_at,
                "student_nickname": row.student_nickname,
                "student_phone": row.student_phone,
                "product_name": row.product_name,
            }
            cards.append(card_dict)

        return cards

    async def get_balance_by_student(
        self,
        db: AsyncSession,
        student_id: int,
        tenant_id: int,
    ) -> dict[str, int]:
        """聚合学员有效会员卡的课时余额（显式 tenant_id 过滤，避免跨租户聚合）。"""
        result = await db.execute(
            select(
                func.coalesce(func.sum(MembershipCard.total_credits), 0).label("total"),
                func.coalesce(func.sum(MembershipCard.used_credits), 0).label("used"),
            ).where(
                MembershipCard.student_id == student_id,
                MembershipCard.tenant_id == tenant_id,
                MembershipCard.status == CardStatus.ACTIVE.value,
            )
        )
        row = result.one()
        total = int(row.total)
        used = int(row.used)

        # 期限卡（不限次数）以 total_credits IS NULL 表示：SUM 会跳过 NULL，
        # 若只做上面的聚合，余额口径会退化成「只统计次卡」。这里单独计数，
        # 由调用方明示「另有 N 张期限卡」，避免用户以为自己的年卡不存在。
        unlimited_result = await db.execute(
            select(func.count())
            .select_from(MembershipCard)
            .where(
                MembershipCard.student_id == student_id,
                MembershipCard.tenant_id == tenant_id,
                MembershipCard.status == CardStatus.ACTIVE.value,
                MembershipCard.total_credits.is_(None),
                MembershipCard.expire_at.is_(None)
                | (MembershipCard.expire_at >= datetime.now(UTC)),
            )
        )
        unlimited_count = int(unlimited_result.scalar() or 0)
        return {
            "total": total,
            "used": used,
            "remaining": max(total - used, 0),
            "unlimited_count": unlimited_count,
        }

    async def get_active_cards_by_student(
        self,
        db: AsyncSession,
        student_id: int,
        tenant_id: int,
    ) -> list[MembershipCard]:
        """获取学员的有效会员卡（返回 ORM 对象列表）"""
        query = (
            select(MembershipCard)
            .where(
                MembershipCard.student_id == student_id,
                MembershipCard.tenant_id == tenant_id,
                MembershipCard.status.in_(
                    [
                        CardStatus.ACTIVE.value,  # 正常（仅展示当前正在使用的卡）
                    ]
                ),
                # 排除已过期的卡（expire_at < now 的卡不应被视为有效卡）
                MembershipCard.expire_at.is_(None)
                | (MembershipCard.expire_at >= datetime.now(UTC)),
            )
            .order_by(MembershipCard.expire_at.asc())
        )

        result = await db.execute(query)
        return list(result.scalars().all())

    async def get_cards_for_update_by_student(
        self,
        db: AsyncSession,
        student_id: int,
        tenant_id: int,
        *,
        statuses: tuple[int, ...] | None = None,
    ) -> list[MembershipCard]:
        """锁定学员卡集（SELECT ... FOR UPDATE，按 id ASC 排序）

        F6.3：期卡预约窗口校验 / 首次激活冲突校验需要覆盖
        ACTIVE、PENDING、FROZEN 三种有效状态；既有
        ``get_active_cards_by_student`` 只取 ACTIVE，会漏判 PENDING/FROZEN
        重叠，因此单独提供该方法。

        - 多行加锁统一按 ``id ASC``，与 F4.3 的死锁规避约定一致。
        - 显式带 tenant_id 条件，租户自动注入仍会叠加（不会放宽隔离）。
        """
        if statuses is None:
            statuses = (
                CardStatus.ACTIVE.value,
                CardStatus.PENDING.value,
                CardStatus.FROZEN.value,
            )

        query = (
            select(MembershipCard)
            .where(
                MembershipCard.student_id == student_id,
                MembershipCard.tenant_id == tenant_id,
                MembershipCard.status.in_(statuses),
            )
            .order_by(MembershipCard.id.asc())
            # FOR NO KEY UPDATE（SQLAlchemy key_share=True）：
            # 1) 与并发 booking 插入时 FK 持有的 FOR KEY SHARE 兼容，避免
            #    “先插 booking 拿 KEY SHARE、再升级 FOR UPDATE”造成死锁；
            # 2) 与其它 NO KEY UPDATE 互斥，仍能串行化扣次/激活。
            .with_for_update(key_share=True)
            # 锁等待期间行可能已被并发事务修改；强制用最新行覆盖 identity map，
            # 否则锁后重检会读到加锁前的陈旧状态（并发激活会重复写流水）。
            .execution_options(populate_existing=True)
        )

        result = await db.execute(query)
        return list(result.scalars().all())

    async def get_active_cards_by_product(
        self,
        db: AsyncSession,
        student_id: int,
        product_id: int,
        tenant_id: int,
        exclude_pending: bool = False,
    ) -> list[MembershipCard]:
        """检查学员是否已有同产品的有效卡

        Args:
            exclude_pending: 是否排除 PENDING 状态的卡
                - False（默认）：用于发卡时检查，包含 PENDING
                - True：用于激活时检查，排除 PENDING（因为 PENDING 卡还没生效）

        有效状态包括：ACTIVE、FROZEN、PENDING（待激活但已发放）
        无效状态包括：EXPIRED、CANCELLED
        """
        from sqlalchemy import select

        valid_statuses = [
            CardStatus.ACTIVE.value,  # 正常
            CardStatus.FROZEN.value,  # 冻结中
        ]
        if not exclude_pending:
            valid_statuses.append(CardStatus.PENDING.value)  # 待激活

        query = select(MembershipCard).where(
            MembershipCard.student_id == student_id,
            MembershipCard.product_id == product_id,
            MembershipCard.tenant_id == tenant_id,
            MembershipCard.status.in_(valid_statuses),
        )

        result = await db.execute(query)
        return list(result.scalars().all())

    async def list_cards(
        self,
        db: AsyncSession,
        *,
        student_id: int | None = None,
        product_id: int | None = None,
        card_type: str | None = None,
        status: list[int] | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict], int]:
        """获取会员卡列表（包含学员和产品关联信息）"""
        from app.modules.membership.models import MembershipCardProduct
        from app.modules.user.models import User

        # 构建带 JOIN 的查询
        base_query = (
            select(
                MembershipCard,
                User.nickname.label("student_nickname"),
                User.phone.label("student_phone"),
                MembershipCardProduct.name.label("product_name"),
            )
            .outerjoin(User, MembershipCard.student_id == User.id)
            .outerjoin(MembershipCardProduct, MembershipCard.product_id == MembershipCardProduct.id)
        )

        count_query = select(func.count()).select_from(MembershipCard)

        # 软删除的卡不再出现在任何列表/统计中（仅作废状态才允许被删除）
        base_query = base_query.where(MembershipCard.deleted_at.is_(None))
        count_query = count_query.where(MembershipCard.deleted_at.is_(None))

        if student_id is not None:
            base_query = base_query.where(MembershipCard.student_id == student_id)
            count_query = count_query.where(MembershipCard.student_id == student_id)

        if product_id is not None:
            base_query = base_query.where(MembershipCard.product_id == product_id)
            count_query = count_query.where(MembershipCard.product_id == product_id)

        if card_type is not None:
            base_query = base_query.where(MembershipCard.card_type == card_type)
            count_query = count_query.where(MembershipCard.card_type == card_type)

        if status is not None:
            if len(status) == 1:
                base_query = base_query.where(MembershipCard.status == status[0])
                count_query = count_query.where(MembershipCard.status == status[0])
            else:
                base_query = base_query.where(MembershipCard.status.in_(status))
                count_query = count_query.where(MembershipCard.status.in_(status))

        if keyword:
            like_pattern = f"%{keyword}%"
            base_query = base_query.where(
                or_(
                    User.nickname.like(like_pattern),
                    User.phone.like(like_pattern),
                )
            )
            count_query = count_query.where(
                MembershipCard.student_id.in_(
                    select(User.id).where(
                        or_(
                            User.nickname.like(like_pattern),
                            User.phone.like(like_pattern),
                        )
                    )
                )
            )

        from app.core.tenant_context import require_tenant_id

        tenant_id = require_tenant_id()
        base_query = base_query.where(MembershipCard.tenant_id == tenant_id)
        count_query = count_query.where(MembershipCard.tenant_id == tenant_id)

        base_query = base_query.order_by(MembershipCard.created_at.desc())

        offset_val = (page - 1) * page_size
        base_query = base_query.offset(offset_val).limit(page_size)

        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        result = await db.execute(base_query)
        rows = result.all()

        # 组装返回数据
        items = []
        for row in rows:
            card = row[0]
            total_credits = getattr(card, "total_credits", None)
            used_credits = getattr(card, "used_credits", 0)
            remaining_credits = None
            if total_credits is not None:
                remaining_credits = total_credits - used_credits

            item = {
                **{c.key: getattr(card, c.key) for c in card.__table__.columns},
                "remaining_credits": remaining_credits,
                "student_nickname": row[1],
                "student_phone": row[2],
                "product_name": row[3],
            }
            items.append(item)

        return items, total

    async def get_expiring_cards(
        self,
        db: AsyncSession,
        before_date: datetime,
    ) -> list[MembershipCard]:
        """获取即将过期的会员卡"""
        from app.core.tenant_context import require_tenant_id

        query = select(MembershipCard).where(
            MembershipCard.expire_at <= before_date,
            MembershipCard.status == 1,  # ACTIVE
            MembershipCard.expire_at.isnot(None),
        )

        tenant_id = require_tenant_id()
        query = query.where(MembershipCard.tenant_id == tenant_id)

        result = await db.execute(query)
        return list(result.scalars().all())

    async def list_renewal_alerts(
        self,
        db: AsyncSession,
        *,
        tenant_id: int,
        before: datetime,
        credits_threshold: int,
        limit: int = 200,
        student_ids: list[int] | None = None,
    ) -> list[dict]:
        """查询「N 天内到期」或「剩余课时不足」的 ACTIVE 卡（只读，供预警使用）。

        ``student_ids`` 非 None 时按学员范围收敛（教师只看本人可管理学员）；
        空列表由 Service 层提前返回，不会走到这里拼 ``IN ()``。
        """
        from app.modules.user.models import User

        remaining = MembershipCard.total_credits - MembershipCard.used_credits
        query = (
            select(
                MembershipCard.id,
                MembershipCard.student_id,
                User.real_name,
                User.nickname,
                MembershipCardProduct.name.label("product_name"),
                MembershipCard.expire_at,
                MembershipCard.total_credits,
                MembershipCard.used_credits,
                MembershipCard.card_type,
            )
            .join(User, User.id == MembershipCard.student_id)
            .outerjoin(
                MembershipCardProduct,
                MembershipCardProduct.id == MembershipCard.product_id,
            )
            .where(
                MembershipCard.tenant_id == tenant_id,
                MembershipCard.status == CardStatus.ACTIVE.value,
                MembershipCard.deleted_at.is_(None),
                or_(
                    (MembershipCard.expire_at.isnot(None))
                    & (MembershipCard.expire_at > datetime.now(UTC))
                    & (MembershipCard.expire_at <= before),
                    (MembershipCard.total_credits.isnot(None))
                    & (remaining <= credits_threshold),
                ),
            )
        )
        if student_ids is not None:
            query = query.where(MembershipCard.student_id.in_(student_ids))

        query = query.order_by(MembershipCard.expire_at.asc().nulls_last()).limit(limit)

        rows = (await db.execute(query)).all()
        return [
            {
                "card_id": row.id,
                "student_id": row.student_id,
                "student_name": row.real_name or row.nickname or f"学员{row.student_id}",
                "product_name": row.product_name or "会员卡",
                "card_type": row.card_type,
                "expire_at": row.expire_at,
                "total_credits": row.total_credits,
                "used_credits": row.used_credits,
                "remaining_credits": (
                    None if row.total_credits is None else row.total_credits - row.used_credits
                ),
            }
            for row in rows
        ]


class MembershipCardTransactionRepository(TenantAwareRepository[MembershipCardTransaction]):
    """会员卡消费流水数据访问层"""

    model_class = MembershipCardTransaction

    async def get_by_idempotency_key(
        self,
        db: AsyncSession,
        idempotency_key: str,
    ) -> MembershipCardTransaction | None:
        """通过幂等键查找流水"""
        from app.core.tenant_context import require_tenant_id

        query = select(MembershipCardTransaction).where(
            MembershipCardTransaction.idempotency_key == idempotency_key,
        )

        tenant_id = require_tenant_id()
        query = query.where(MembershipCardTransaction.tenant_id == tenant_id)

        result = await db.execute(query)
        return result.scalar_one_or_none()

    async def list_transactions(
        self,
        db: AsyncSession,
        *,
        card_id: int | None = None,
        card_ids: list[int] | None = None,
        operation_type: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[MembershipCardTransaction], int]:
        """获取消费流水列表"""
        base_query = select(MembershipCardTransaction)
        count_query = select(func.count()).select_from(MembershipCardTransaction)

        if card_id is not None:
            base_query = base_query.where(MembershipCardTransaction.card_id == card_id)
            count_query = count_query.where(MembershipCardTransaction.card_id == card_id)

        # F6.11 T6.11.1：按卡集合过滤（学员本人全部卡流水；纯增量，不影响既有 card_id 调用方）
        if card_ids is not None:
            base_query = base_query.where(MembershipCardTransaction.card_id.in_(card_ids))
            count_query = count_query.where(MembershipCardTransaction.card_id.in_(card_ids))

        if operation_type is not None:
            base_query = base_query.where(
                MembershipCardTransaction.operation_type == operation_type
            )
            count_query = count_query.where(
                MembershipCardTransaction.operation_type == operation_type
            )

        from app.core.tenant_context import require_tenant_id

        tenant_id = require_tenant_id()
        base_query = base_query.where(MembershipCardTransaction.tenant_id == tenant_id)
        count_query = count_query.where(MembershipCardTransaction.tenant_id == tenant_id)

        base_query = base_query.order_by(MembershipCardTransaction.created_at.desc())

        offset_val = (page - 1) * page_size
        base_query = base_query.offset(offset_val).limit(page_size)

        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        result = await db.execute(base_query)
        items = list(result.scalars().all())

        return items, total


class MembershipCardFreezeRepository(TenantAwareRepository[MembershipCardFreeze]):
    """会员卡冻结记录数据访问层"""

    model_class = MembershipCardFreeze

    async def list_freezes(
        self,
        db: AsyncSession,
        *,
        card_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[MembershipCardFreeze], int]:
        """获取冻结记录列表"""
        base_query = select(MembershipCardFreeze)
        count_query = select(func.count()).select_from(MembershipCardFreeze)

        if card_id is not None:
            base_query = base_query.where(MembershipCardFreeze.card_id == card_id)
            count_query = count_query.where(MembershipCardFreeze.card_id == card_id)

        from app.core.tenant_context import require_tenant_id

        tenant_id = require_tenant_id()
        base_query = base_query.where(MembershipCardFreeze.tenant_id == tenant_id)
        count_query = count_query.where(MembershipCardFreeze.tenant_id == tenant_id)

        base_query = base_query.order_by(MembershipCardFreeze.created_at.desc())

        offset_val = (page - 1) * page_size
        base_query = base_query.offset(offset_val).limit(page_size)

        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        result = await db.execute(base_query)
        items = list(result.scalars().all())

        return items, total
