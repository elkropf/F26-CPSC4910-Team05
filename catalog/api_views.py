from .ebay_api import refresh_ebay_product


import json

from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from accounts.notifications import create_notification

from accounts.models import (
    Product,
    Order,
    OrderItem,
    OrderStatus,
    Points,
    Driver,
    DriverOrganization,
    Sponsor,
)


def _driver(request):
    if not request.user.is_authenticated:
        return None, JsonResponse(
            {"error": "Please log in."}, status=401
        )

    if request.user.user_type != "driver":
        return None, JsonResponse(
            {"error": "Driver account required."}, status=403
        )

    try:
        return request.user.driver, None
    except Driver.DoesNotExist:
        return None, JsonResponse(
            {"error": "Driver profile not found."}, status=404
        )


def _driver_organization_id(driver):
    # Use the driver's assigned organization.
    # The project expects one sponsor per driver.
    return (
        DriverOrganization.objects.filter(driver=driver)
        .order_by("id")
        .values_list("organization_id", flat=True)
        .first()
    )


def _product_dict(product):
    return {
        "id": product.pk,
        "name": product.product_name,
        "description": product.product_description,
        "points": product.points_value,
        "organization_id": product.organization_id,
    }


@require_GET
def products(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Please log in."}, status=401
        )

    if request.user.user_type == "sponsor":
        try:
            sponsor = request.user.sponsor
        except Sponsor.DoesNotExist:
            return JsonResponse(
                {"error": "Sponsor profile not found."},
                status=404,
            )

        if sponsor.organization_id is None:
            return JsonResponse(
                {"error": "Sponsor has no organization."},
                status=400,
            )

        queryset = Product.objects.filter(
            organization_id=sponsor.organization_id
        )

    elif request.user.user_type == "driver":
        driver, error = _driver(request)

        if error is not None:
            return error

        organization_id = _driver_organization_id(driver)

        if organization_id is None:
            return JsonResponse({"products": []})

        queryset = Product.objects.filter(
            organization_id=organization_id
        )

    else:
        return JsonResponse(
            {"error": "Catalog unavailable for this role."},
            status=403,
        )

    if request.user.user_type == "driver":
        queryset = queryset.filter(
            family_friendly_approved=True
        ).exclude(ebay_item_id="")

    products = []

    for product in queryset.filter(is_active=True).order_by("id"):
        available = refresh_ebay_product(product)
        data = _product_dict(product)
        data["available"] = available is True
        data["family_friendly_approved"] = product.family_friendly_approved
        data["ebay_linked"] = bool(product.ebay_item_id)
        products.append(data)

    return JsonResponse({"products": products})


@require_GET
def points(request):
    driver, error = _driver(request)

    if error is not None:
        return error

    organization_id = _driver_organization_id(driver)

    if organization_id is None:
        return JsonResponse({"points": 0})

    balance = Points.objects.filter(
        driver=driver,
        organization_id=organization_id
    ).first()

    if balance is None:
        return JsonResponse({"points": 0})

    return JsonResponse({
        "points": balance.points_balance
    })


def _cart_dict(driver, organization_id=None):
    orders = Order.objects.filter(driver=driver)

    if organization_id is not None:
        orders = orders.filter(organization_id=organization_id)

    order = (
        orders.filter(
            order_status=OrderStatus.PENDING,
        )
        .first()
    )

    if order is None:
        return {"items": [], "total_points": 0}

    return {
        "items": [
            {
                "id": item.pk,
                "name": item.product.product_name,
                "quantity": item.quantity,
                "points": item.points_cost,
            }
            for item in order.items.select_related("product")
        ],
        "total_points": order.total_points,
    }


@require_GET
def cart(request):
    driver, error = _driver(request)

    if error is not None:
        return error

    return JsonResponse({"cart": _cart_dict(driver, getattr(request, "view_as_organization_id", None))})


@require_POST
@transaction.atomic
def add_to_cart(request):
    driver, error = _driver(request)

    if error is not None:
        return error

    try:
        payload = json.loads(request.body)
        product_id = int(payload["product_id"])
    except (
        KeyError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
    ):
        return JsonResponse(
            {"error": "Valid product_id required."},
            status=400,
        )

    organization_id = _driver_organization_id(driver)

    if organization_id is None:
        return JsonResponse(
            {"error": "You must belong to a sponsor first."},
            status=403,
        )

    product = Product.objects.filter(
        pk=product_id,
        organization_id=organization_id,
    ).first()

    if product is None:
        return JsonResponse(
            {"error": "Product not found in your sponsor's store."},
            status=404,
        )

    if refresh_ebay_product(product, force=True) is not True:
        return JsonResponse(
            {"error": "Product is unavailable or could not be verified."},
            status=409,
        )

    order = (
        Order.objects.select_for_update()
        .filter(
            driver=driver,
            order_status=OrderStatus.PENDING,
        )
        .first()
    )

    if order is None:
        order = Order.objects.create(
            driver=driver,
            organization=product.organization,
            total_points=0,
            order_status=OrderStatus.PENDING,
        )

    elif order.organization_id != organization_id:
        return JsonResponse(
            {
                "error": (
                    "Your pending cart belongs to another "
                    "organization. Clear it before continuing."
                )
            },
            status=400,
        )

    item, created = OrderItem.objects.get_or_create(
        order=order,
        product=product,
        defaults={
            "quantity": 1,
            "points_cost": product.points_value,
        }
    )

    if created:
        difference = product.points_value
    else:
        old_cost = item.quantity * item.points_cost

        item.quantity += 1
        item.points_cost = product.points_value

        difference = (
            item.quantity * item.points_cost - old_cost
        )

        item.save(update_fields=["quantity", "points_cost"])

    order.total_points = (
        F("total_points") + difference
    )

    order.save(update_fields=["total_points"])

    return JsonResponse({"message": "Added to cart."})


@require_POST
@transaction.atomic
def remove_from_cart(request, item_id):
    driver, error = _driver(request)

    if error is not None:
        return error

    item = (
        OrderItem.objects.select_related("order")
        .filter(
            pk=item_id,
            order__driver=driver,
            order__order_status=OrderStatus.PENDING,
        )
        .first()
    )

    organization_id = getattr(request, "view_as_organization_id", None)

    if item is not None and organization_id is not None:
        if item.order.organization_id != organization_id:
            return JsonResponse({"error": "Cart item not found."}, status=404)

    if item is None:
        return JsonResponse(
            {"error": "Cart item not found."},
            status=404,
        )

    order = item.order

    order.total_points = (
        F("total_points") - item.points_cost * item.quantity
    )

    order.save(update_fields=["total_points"])
    item.delete()

    return JsonResponse({"message": "Removed from cart."})



@require_POST
@transaction.atomic
def checkout(request):
    driver, error = _driver(request)

    if error is not None:
        return error

    order = (
        Order.objects.select_for_update()
        .filter(
            driver=driver,
            order_status=OrderStatus.PENDING,
        )
        .first()
    )

    if order is None or not order.items.exists():
        return JsonResponse(
            {"error": "Cart is empty."},
            status=400,
        )

    organization_id = _driver_organization_id(driver)

    if organization_id != order.organization_id:
        return JsonResponse(
            {"error": "This cart is not for your assigned sponsor."},
            status=403,
        )

    items = list(order.items.select_related("product"))
    updated_prices = []
    total_points = 0

    for item in items:
        product = item.product

        if refresh_ebay_product(product, force=True) is not True:
            return JsonResponse(
                {"error": f"{product.product_name} is unavailable or could not be verified."},
                status=409,
            )

        cost = product.points_value if product.ebay_item_id else item.points_cost

        if cost != item.points_cost:
            updated_prices.append((item, cost))

        total_points += cost * item.quantity

    if updated_prices:
        for item, cost in updated_prices:
            item.points_cost = cost
            item.save(update_fields=["points_cost"])

        order.total_points = total_points
        order.save(update_fields=["total_points"])

        return JsonResponse(
            {"error": "Product prices changed. Review your updated cart and try again."},
            status=409,
        )

    points = (
        Points.objects.select_for_update()
        .filter(
            driver=driver,
            organization_id=order.organization_id,
        )
        .first()
    )

    if points is None:
        return JsonResponse(
            {"error": "Points account not found."},
            status=404,
        )

    if points.points_balance < order.total_points:
        return JsonResponse(
            {"error": "Not enough points."},
            status=400,
        )

    total = order.total_points

    points.points_balance = F("points_balance") - total
    points.save(update_fields=["points_balance"])

    order.order_status = OrderStatus.PROCESSING
    order.save(update_fields=["order_status"])

    summary = ", ".join(
        f"{item.quantity}x {item.product.product_name}"
        for item in items
    )

    create_notification(
        user=driver.user,
        notification_type="order",
        organization=order.organization,
        message=f"Order #{order.id} placed: {summary}. Total: {total} points."
    )

    sponsors = Sponsor.objects.filter(
        organization_id=order.organization_id
    ).select_related("user")

    for sponsor in sponsors:
        create_notification(
            user=sponsor.user,
            notification_type="order",
            organization=order.organization,
            message=f"{driver.user.username} placed order #{order.id}."
        )

    return JsonResponse({
        "message": f"Order #{order.pk} placed successfully."
    })

    driver, error = _driver(request)

    if error is not None:
        return error

    order = (
        Order.objects.select_for_update()
        .filter(
            driver=driver,
            order_status=OrderStatus.PENDING,
        )
        .first()
    )

    if order is None or not order.items.exists():
        return JsonResponse(
            {"error": "Cart is empty."},
            status=400,
        )

    organization_id = _driver_organization_id(driver)

    if organization_id != order.organization_id:
        return JsonResponse(
            {"error": "This cart is not for your assigned sponsor."},
            status=403,
        )

    points = (
        Points.objects.select_for_update()
        .filter(
            driver=driver,
            organization_id=order.organization_id,
        )
        .first()
    )

    if points is None:
        return JsonResponse(
            {"error": "Points account not found."},
            status=404,
        )

    if points.points_balance < order.total_points:
        return JsonResponse(
            {"error": "Not enough points."},
            status=400,
        )

    points.points_balance = (
        F("points_balance") - order.total_points
    )
    points.save(update_fields=["points_balance"])

    order.order_status = OrderStatus.PROCESSING
    order.save(update_fields=["order_status"])

    return JsonResponse({
        "message": f"Order #{order.pk} placed successfully."
    })


@require_GET
def order_history(request):
    driver, error = _driver(request)

    if error is not None:
        return error

    orders = Order.objects.filter(
        driver=driver
    ).exclude(
        order_status=OrderStatus.PENDING
    ).prefetch_related(
        "items__product"
    ).order_by("-created_at")

    organization_id = getattr(request, "view_as_organization_id", None)

    if organization_id is not None:
        orders = orders.filter(organization_id=organization_id)

    results = []

    for order in orders:
        items = []

        for item in order.items.all():
            items.append({
                "id": item.id,
                "name": item.product.product_name,
                "quantity": item.quantity,
                "points": item.points_cost
            })

        results.append({
            "id": order.id,
            "status": order.order_status,
            "points": order.total_points,
            "created_at": order.created_at.isoformat(),
            "items": items
        })

    return JsonResponse({"orders": results})
