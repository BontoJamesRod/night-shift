"""Quillfish checkout, release r43."""

BANNER = "Free UK delivery on orders over 40.00"
ORDER_COLUMNS = ("customer_id", "total_cents", "created")


def order_total(cart):
    subtotal = sum(line["price_cents"] * line["qty"] for line in cart["lines"])
    coupon = cart.get("coupon")
    if coupon:
        subtotal -= subtotal * coupon["percent"] // 100
    delivery = 0 if subtotal >= 4000 else 495
    return subtotal + delivery
