from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.representations import timestamp
from app.schemas.orders.models import Order, Payment
from app.schemas.parcels.models import OrderItem, OrderParcel
from app.schemas.refunds.models import Refund
from app.schemas.returns.models import ReturnRequest


def optional_time(value):
    return timestamp(value) if value is not None else None


def order_summaries(session: Session, orders: Sequence[Order]) -> list[dict]:
    if not orders:
        return []
    grouped_counts = session.execute(
        select(OrderParcel.order_id, OrderParcel.status, func.count())
        .where(OrderParcel.order_id.in_([order.id for order in orders]))
        .group_by(OrderParcel.order_id, OrderParcel.status)
    )
    counts_by_order = defaultdict(dict)
    for order_id, status, count in grouped_counts:
        counts_by_order[order_id][status] = count
    return [
        {"id": str(order.id), "status": order.status, "total_amount": order.total_amount, "currency": "TOMAN",
         "placed_at": timestamp(order.placed_at), "updated_at": timestamp(order.updated_at),
         "parcel_status_counts": counts_by_order[order.id]}
        for order in orders
    ]


def _receipt_rows_by_parcel(session: Session, model, parcel_ids: list[int]) -> dict:
    grouped = defaultdict(list)
    if parcel_ids:
        rows = session.scalars(
            select(model).where(model.parcel_id.in_(parcel_ids)).order_by(model.parcel_id, model.id)
        )
        for row in rows:
            grouped[row.parcel_id].append(row)
    return grouped


def order_data(session: Session, order: Order) -> dict:
    payment = session.scalar(select(Payment).where(Payment.order_id == order.id))
    parcels = session.scalars(select(OrderParcel).where(OrderParcel.order_id == order.id).order_by(OrderParcel.id)).all()
    parcel_ids = [parcel.id for parcel in parcels]
    items_by_parcel = _receipt_rows_by_parcel(session, OrderItem, parcel_ids)
    returns_by_parcel = _receipt_rows_by_parcel(session, ReturnRequest, parcel_ids)
    refunds_by_parcel = _receipt_rows_by_parcel(session, Refund, parcel_ids)
    parcel_data = []
    for parcel in parcels:
        items = items_by_parcel[parcel.id]
        returns = returns_by_parcel[parcel.id]
        refunds = refunds_by_parcel[parcel.id]
        parcel_data.append({
            "id": str(parcel.id), "shop_id": str(parcel.shop_id), "shipping_fee": parcel.shipping_fee,
            "status": parcel.status, "tracking_code": parcel.tracking_code,
            "items": [{"id": str(item.id), "product_id": str(item.product_id), "product_title": item.product_title, "unit_price": item.unit_price, "quantity": item.quantity} for item in items],
            "return_requests": [{"id": str(row.id), "parcel_id": str(row.parcel_id), "reason_text": row.reason_text, "status": row.status, "response_note": row.response_note, "created_at": timestamp(row.created_at), "decided_at": optional_time(row.decided_at)} for row in returns],
            "refunds": [{"id": str(row.id), "parcel_id": str(row.parcel_id), "amount": row.amount, "reason": row.reason, "return_request_id": str(row.return_request_id) if row.return_request_id is not None else None, "created_at": timestamp(row.created_at)} for row in refunds],
            "created_at": timestamp(parcel.created_at), "updated_at": timestamp(parcel.updated_at),
            "shipped_at": optional_time(parcel.shipped_at), "delivered_at": optional_time(parcel.delivered_at),
            "cancelled_at": optional_time(parcel.cancelled_at), "settled_at": optional_time(parcel.settled_at),
        })
    return {
        "id": str(order.id), "status": order.status, "total_amount": order.total_amount, "currency": "TOMAN",
        "shipping_address": {"recipient_name": order.ship_recipient_name, "recipient_phone": order.ship_recipient_phone,
                             "province": order.ship_province, "city": order.ship_city, "address_line": order.ship_address_line,
                             "postal_code": order.ship_postal_code},
        "parcels": parcel_data,
        "payment": {"id": str(payment.id), "method": payment.method, "amount": payment.amount, "created_at": timestamp(payment.created_at)} if payment is not None else None,
        "placed_at": timestamp(order.placed_at), "updated_at": timestamp(order.updated_at), "cancelled_at": optional_time(order.cancelled_at),
    }
