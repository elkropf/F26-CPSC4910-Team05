import json

from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from accounts.audit import record_event
from accounts.models import Order, OrderStatus, Points
from accounts.notifications import create_notification
from .api_views import _driver, _driver_organization_id
from .ebay_api import refresh_ebay_product


@require_POST
@transaction.atomic
def cancel_order(request, order_id, update=False):
    driver, error = _driver(request)
    if error is not None:
        return error

    order = (
        Order.objects.select_for_update()
        .filter(id=order_id, driver=driver)
        .first()
    )
    organization_id = getattr(request, "view_as_organization_id", None)

    if order is not None and organization_id is not None:
        if order.organization_id != organization_id:
            return JsonResponse({"error": "Order not found."}, status=404)

    if order is None:
        return JsonResponse({"error": "Order not found."}, status=404)

    if order.order_status not in (OrderStatus.APPROVED, OrderStatus.PROCESSING):
        return JsonResponse(
            {"error": "This order cannot be cancelled."}, status=400
        )

    balance = (
        Points.objects.select_for_update()
        .filter(driver=driver, organization_id=order.organization_id)
        .first()
    )
    if balance is None:
        return JsonResponse({"error": "Points account not found."}, status=404)

    if update:
        try:
            data = json.loads(request.body)
            item_id = int(data["item_id"])
            quantity = data["quantity"]

            if type(quantity) is not int or not 0 <= quantity <= 99:
                raise ValueError

        except (KeyError, TypeError, ValueError):
            return JsonResponse(
                {"error": "Enter a quantity between 0 and 99."},
                status=400
            )

        items = list(order.items.select_for_update())

        item = next(
            (entry for entry in items if entry.id == item_id),
            None
        )

        if item is None:
            return JsonResponse(
                {"error": "Order item not found."},
                status=404
            )

        if quantity == item.quantity:
            return JsonResponse({"message": "Quantity unchanged."})

        if quantity == 0 and len(items) == 1:
            return JsonResponse(
                {"error": "Use Cancel Order to remove the final item."},
                status=400
            )

        if quantity > item.quantity:
            if (
                order.organization_id != _driver_organization_id(driver)
                or not order.organization.is_active
            ):
                return JsonResponse(
                    {"error": "You no longer belong to this sponsor."},
                    status=403
                )

            if (
                refresh_ebay_product(item.product, force=True) is not True
                or item.product.points_value != item.points_cost
            ):
                return JsonResponse(
                    {"error": "Price or availability changed. Place a new order."},
                    status=409
                )

        difference = (quantity - item.quantity) * item.points_cost

        new_balance = balance.points_balance - difference
        new_total = order.total_points + difference

        if not 0 <= new_balance <= 4294967295:
            return JsonResponse(
                {"error": "Insufficient points or invalid balance."},
                status=400
            )

        if not 0 <= new_total <= 4294967295:
            return JsonResponse(
                {"error": "Invalid order total."},
                status=400
            )

        product_name = item.product.product_name

        if quantity == 0:
            item.delete()
        else:
            item.quantity = quantity
            item.save(update_fields=["quantity"])

        balance.points_balance = new_balance
        balance.save(update_fields=["points_balance"])

        order.total_points = new_total
        order.save(update_fields=["total_points", "updated_at"])

        message = (
            f"Order #{order.id} updated: {product_name}, "
            f"quantity {quantity}. Total: {new_total} points."
        )

        record_event(
            action="driver.order_updated",
            actor=request.user,
            organization=order.organization,
            record_type="order",
            record_id=order.id,
            description=message
        )

        create_notification(
            user=request.user,
            organization=order.organization,
            notification_type="order",
            message=message
        )

        return JsonResponse({"message": message})

    balance.points_balance = F("points_balance") + order.total_points
    balance.save(update_fields=["points_balance"])

    order.order_status = OrderStatus.CANCELLED
    order.save(update_fields=["order_status", "updated_at"])

    record_event(
        action="driver.order_cancelled",
        actor=request.user,
        organization=order.organization,
        record_type="order",
        record_id=order.id,
        description=f"Cancelled order #{order.id} and refunded {order.total_points} points.",
    )
    create_notification(
        user=request.user,
        notification_type="order",
        organization=order.organization,
        message=f"Order #{order.id} cancelled. {order.total_points} points refunded.",
    )

    return JsonResponse({"message": f"Order #{order.id} cancelled and points refunded."})
