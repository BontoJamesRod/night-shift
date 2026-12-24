"""Quillfish checkout, release r42."""

BANNER = "Free delivery over 40.00"
ORDER_COLUMNS = ("customer_id", "total_cents", "created")


def order_total(cart):
    subtotal = sum(line["price_cents"] * line["qty"] for line in cart["lines"])
    subtotal -= subtotal * cart["coupon"]["percent"] // 100
    delivery = 0 if subtotal >= 4000 else 495
    return subtotal + delivery
