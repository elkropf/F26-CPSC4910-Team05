from datetime import timedelta
from django.utils import timezone
from django.utils.dateparse import parse_datetime

import json
import os
from pathlib import Path
from dotenv import load_dotenv
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen
import base64

from django.core import signing
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from accounts.models import Product, Sponsor
from accounts.audit import record_event

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def sponsor_for(request):
    if not request.user.is_authenticated:
        return None, JsonResponse({"error": "Please log in."}, status=401)

    if request.user.user_type != "sponsor":
        return None, JsonResponse({"error": "Sponsors only."}, status=403)

    try:
        sponsor = request.user.sponsor
    except Sponsor.DoesNotExist:
        return None, JsonResponse({"error": "Sponsor profile missing."}, status=404)

    if sponsor.organization_id is None:
        return None, JsonResponse({
            "error": "Your sponsor needs an organization assigned."
        }, status=400)

    if not request.user.is_active or not sponsor.organization.is_active:
        return None, JsonResponse({
            "error": "Account or organization is inactive."
        }, status=403)

    return sponsor, None

def get_ebay_token():
    client_id = os.getenv("EBAY_CLIENT_ID")
    client_secret = os.getenv("EBAY_CLIENT_SECRET")

    credentials = base64.b64encode(
        f"{client_id}:{client_secret}".encode()
    ).decode()

    data = urlencode({
        "grant_type": "client_credentials",
        "scope": "https://api.ebay.com/oauth/api_scope"
    }).encode()

    req = Request(
        "https://api.ebay.com/identity/v1/oauth2/token",
        data=data,
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded"
        },
        method="POST"
    )

    with urlopen(req, timeout=15) as response:
        return json.load(response)["access_token"]
@require_GET
def ebay_search(request):
    sponsor, error = sponsor_for(request)
    if error is not None:
        return error

    q = request.GET.get("q", "").strip()[:100]

    if not q:
        return JsonResponse({"error": "Enter a search term."}, status=400)

    access_token = get_ebay_token()

    if not access_token:
        return JsonResponse({
            "error": "CATALOG_AUTH_KEY is missing in .env."
        }, status=503)

    if access_token.lower().startswith("bearer "):
        access_token = access_token[7:].strip()

    try:
        search_url = (
            "https://api.ebay.com/buy/browse/v1/item_summary/search?"
            + urlencode({"q": q, "limit": 10})
        )

        ebay_request = Request(
            search_url,
            headers={
                "Authorization": "Bearer " + access_token,
                "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
            }
        )

        with urlopen(ebay_request, timeout=10) as response:
            data = json.load(response)

    except HTTPError as exc:
        if exc.code in (401, 403):
            return JsonResponse({
                "error": "eBay rejected catalogue_auth_key. "
                         "The token may be invalid or expired."
            }, status=502)

        return JsonResponse({
            "error": f"eBay HTTP error {exc.code}."
        }, status=502)

    except (URLError, TimeoutError, ValueError) as exc:
        return JsonResponse({
            "error": f"eBay request failed: {exc}"
        }, status=502)

    results = []

    for item in data.get("itemSummaries", []):
        price = item.get("price", {})

        if (
            price.get("currency") != "USD"
            or not price.get("value")
            or not item.get("title")
            or not item.get("itemId")
        ):
            continue

        signed = signing.dumps(
            {
                "title": item["title"],
                "price": price["value"],
                "item_id": item["itemId"]
            },
            salt="ebay-catalog"
        )

        results.append({
            "title": item["title"],
            "price": price["value"],
            "image": (item.get("image") or {}).get("imageUrl"),
            "token": signed,
        })

    return JsonResponse({"results": results})


@require_POST
def ebay_add(request):
    sponsor, error = sponsor_for(request)

    if error is not None:
        return error

    try:
        body = json.loads(request.body)

        if body.get("family_friendly_approved") is not True:
            return JsonResponse({
                "error": "Confirm this product is suitable for G/PG audiences."
            }, status=400)

        item = signing.loads(
            body["token"],
            salt="ebay-catalog",
            max_age=600
        )

        price = Decimal(item["price"])

        if price < 0:
            raise ValueError("Invalid price")

        points = round(
            price * Decimal(str(sponsor.organization.points_per_dollar))
        )

        product = Product.objects.create(
            organization=sponsor.organization,
            product_name=item["title"],
            product_description="eBay reward",
            ebay_item_id=item["item_id"],
            family_friendly_approved=True,
            points_value=points,
        )

    except (
        KeyError,
        TypeError,
        ValueError,
        InvalidOperation,
        json.JSONDecodeError,
        signing.BadSignature,
    ):
        return JsonResponse({
            "error": "Invalid or expired selection. Search again."
        }, status=400)

    record_event(
        action="catalog.product_approved",
        actor=request.user,
        organization=sponsor.organization,
        record_type="product",
        record_id=product.pk,
        description=f"Approved and added {product.product_name}."
    )

    return JsonResponse({
        "message": f"Added {product.product_name} to catalog."
    }, status=201)


def refresh_ebay_product(product, force=False):
    if not product.is_active:
        return False

    if not product.family_friendly_approved:
        return False

    if not product.ebay_item_id:
        return False

    now = timezone.now()

    if not force and product.ebay_checked_at:
        if now - product.ebay_checked_at < timedelta(minutes=5):
            return product.ebay_available is True

    try:
        token = get_ebay_token()

        url = (
            "https://api.ebay.com/buy/browse/v1/item/"
            + quote(product.ebay_item_id, safe="")
            + "?fieldgroups=COMPACT"
        )

        req = Request(url, headers={
            "Authorization": "Bearer " + token,
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
        })

        try:
            with urlopen(req, timeout=10) as response:
                item = json.load(response)

        except HTTPError as exc:
            if exc.code != 404:
                raise

            product.ebay_available = False
            product.ebay_checked_at = now
            product.save(update_fields=[
                "ebay_available", "ebay_checked_at"
            ])
            return False

        statuses = {
            entry.get("estimatedAvailabilityStatus")
            for entry in item.get("estimatedAvailabilities", [])
        }

        available = bool(
            statuses & {"IN_STOCK", "LIMITED_STOCK"}
        )

        end_date = item.get("itemEndDate")

        if end_date and parse_datetime(end_date) <= now:
            available = False

        price = item.get("price", {})

        if price.get("currency") != "USD":
            return None

        value = Decimal(price["value"])

        if not value.is_finite() or value <= 0:
            return None

        points = round(
            value * Decimal(str(product.organization.points_per_dollar))
        )

        if not 0 < points <= 4294967295:
            return None

        product.points_value = points
        product.ebay_available = available
        product.ebay_checked_at = now

        product.save(update_fields=[
            "points_value",
            "ebay_available",
            "ebay_checked_at",
        ])

        return available

    except (
        URLError, TimeoutError, ValueError,
        TypeError, KeyError, InvalidOperation
    ):
        return None


@require_POST
def approve_product(request, item_id):
    sponsor, error = sponsor_for(request)

    if error is not None:
        return error

    product = Product.objects.filter(
        pk=item_id,
        organization=sponsor.organization,
        is_active=True
    ).first()

    if product is None:
        return JsonResponse({
            "error": "Product not found in your catalog."
        }, status=404)

    try:
        data = json.loads(request.body)

        if data.get("family_friendly_approved") is not True:
            raise ValueError

    except (ValueError, AttributeError, TypeError):
        return JsonResponse({
            "error": "Product approval is required."
        }, status=400)

    if not product.ebay_item_id:
        return JsonResponse({
            "error": "Search eBay and re-add this product first."
        }, status=400)

    product.family_friendly_approved = True
    product.ebay_checked_at = None

    product.save(update_fields=[
        "family_friendly_approved",
        "ebay_checked_at"
    ])

    record_event(
        action="catalog.product_approved",
        actor=request.user,
        organization=sponsor.organization,
        record_type="product",
        record_id=product.pk,
        description=f"Approved {product.product_name} for G/PG audiences."
    )

    return JsonResponse({"message": "Product approved."})
