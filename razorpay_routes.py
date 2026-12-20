import db
import os
import re
import time
import hmac
import hashlib
import urllib.parse
from flask import request, jsonify, redirect

# Keep payment secrets in the deployment environment only.
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "rzp_live_TqqwYG8BtQ1lSZ")
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()

PACKS = {
    "pack10": {
        "amount_inr": 20,
        "amount_paise": 2000,
        "credits": 1,
        "days": None,
        "title": "₹20 Instant Single Export Pass",
        "description": "1 Video Export (1080p Ultra HD)"
    },
    "pack20": {
        "amount_inr": 20,
        "amount_paise": 2000,
        "credits": 1,
        "days": None,
        "title": "₹20 Instant Single Export Pass",
        "description": "1 Video Export (1080p Ultra HD)"
    },
    "pack50": {
        "amount_inr": 50,
        "amount_paise": 5000,
        "credits": 7,
        "days": 7,
        "title": "₹50 Weekly Creator Pack",
        "description": "7 Video Exports (Valid for 7 Days)"
    }
}

DISCOUNT_COUPONS = {
    "KEIX15": {
        "code": "keix 15",
        "discounts": {
            "pack10": 5,
            "pack20": 5,
            "pack50": 10
        }
    },
    "FAIZAN30": {
        "code": "faizan 30",
        "discounts": {
            "pack10": 5,
            "pack20": 5,
            "pack50": 10
        }
    }
}

def register_razorpay_routes(app, WORK):
    try:
        import razorpay
        rzp_client = razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET)) if RAZORPAY_KEY_SECRET else None
    except Exception as e:
        rzp_client = None

    @app.get("/api/payment/config")
    def get_payment_config():
        """Returns public Razorpay Key ID and available packs."""
        return jsonify({
            "key_id": RAZORPAY_KEY_ID,
            "available": bool(rzp_client and db.db_is_ready()),
            "packs": {k: {"amount": v["amount_inr"], "credits": v["credits"], "days": v["days"], "title": v["title"]} for k, v in PACKS.items()}
        })

    @app.post("/api/payment/create-order")
    def create_order():
        """Creates an official Razorpay Order ID for ₹20 (Single) or ₹50 (Weekly) pack, with optional discount coupons."""
        data = request.get_json(force=True) or {}
        if not db.db_is_ready():
            return jsonify(ok=False, error="Purchases are temporarily unavailable while the credit database is offline. Please retry later."), 503
        if not rzp_client or not RAZORPAY_KEY_SECRET:
            return jsonify(ok=False, error="Payment gateway is not configured on the server."), 503
        if not str(data.get("device_id") or data.get("email") or "").strip():
            return jsonify(ok=False, error="Could not link this purchase to your account. Please sign in and retry."), 400
        pack_id = data.get("pack_id", "pack10")
        if pack_id not in PACKS:
            return jsonify(ok=False, error="Invalid pack selected"), 400

        pack = PACKS[pack_id]
        raw_code = (data.get("coupon_code") or "").strip()
        norm_code = re.sub(r"\s+", "", raw_code.upper())

        discount_inr = 0
        applied_coupon = None
        if norm_code in DISCOUNT_COUPONS:
            coupon_info = DISCOUNT_COUPONS[norm_code]
            discount_inr = coupon_info["discounts"].get(pack_id, 0)
            applied_coupon = coupon_info["code"]

        final_amount_inr = max(1, pack["amount_inr"] - discount_inr)
        amount_paise = final_amount_inr * 100
        receipt_id = f"rcpt_{int(time.time())}_{pack_id}"

        if not rzp_client:
            return jsonify(ok=False, error="Razorpay SDK not initialized on server"), 500

        try:
            # 1. Standard Order
            order_data = {
                "amount": amount_paise,
                "currency": "INR",
                "receipt": receipt_id,
                "payment_capture": 1,
                "notes": {
                    "pack_id": pack_id,
                    "credits": pack["credits"],
                    "days": str(pack["days"]),
                    "user_id": str(data.get("user_id") or ""),
                    "email": str(data.get("email") or ""),
                    "name": str(data.get("name") or ""),
                    "phone": str(data.get("phone") or ""),
                    "device_id": str(data.get("device_id") or ""),
                    "coupon_code": applied_coupon or "",
                    "discount_inr": str(discount_inr),
                    "amount_inr": str(final_amount_inr)
                }
            }
            rzp_order = rzp_client.order.create(data=order_data)

            return jsonify({
                "ok": True,
                "order_id": rzp_order.get("id"),
                "amount": amount_paise,
                "amount_inr": final_amount_inr,
                "discount_inr": discount_inr,
                "coupon_code": applied_coupon,
                "currency": "INR",
                "key_id": RAZORPAY_KEY_ID,
                "pack": pack
            })
        except Exception as e:
            return jsonify(ok=False, error=f"Razorpay order creation failed: {str(e)}"), 500

    @app.post("/api/payment/verify")
    def verify_payment():
        """Verifies Razorpay payment signature and credits the user account."""
        data = request.get_json(force=True) or {}
        razorpay_order_id = data.get("razorpay_order_id")
        razorpay_payment_id = data.get("razorpay_payment_id")
        razorpay_signature = data.get("razorpay_signature")
        if not (razorpay_order_id and razorpay_payment_id and razorpay_signature):
            return jsonify(ok=False, error="Missing payment verification parameters"), 400
        if not rzp_client or not RAZORPAY_KEY_SECRET or not db.db_is_ready():
            return jsonify(ok=False, error="Payment verification is temporarily unavailable. Do not pay again; retry verification or contact support."), 503

        # Cryptographic signature verification using HMAC-SHA256
        msg = f"{razorpay_order_id}|{razorpay_payment_id}"
        expected_sig = hmac.new(
            RAZORPAY_KEY_SECRET.encode("utf-8"),
            msg.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(expected_sig, razorpay_signature):
            return jsonify(ok=False, error="Invalid payment signature! Payment cannot be verified."), 400

        # Use the server-side order notes, never the client-supplied pack or identity.
        try:
            order_info = rzp_client.order.fetch(razorpay_order_id)
        except Exception as e:
            print("Razorpay order lookup failed after payment verification:", e)
            return jsonify(ok=False, error="Payment was received, but order details could not be confirmed. Do not pay again; retry verification shortly."), 503
        if not order_info or order_info.get("id") != razorpay_order_id:
            return jsonify(ok=False, error="Payment order could not be confirmed. Do not pay again; contact support."), 400
        try:
            payment_info = rzp_client.payment.fetch(razorpay_payment_id)
            if payment_info.get("order_id") != razorpay_order_id:
                return jsonify(ok=False, error="Payment does not match this order. Contact support."), 400
            if payment_info.get("status") == "authorized":
                rzp_client.payment.capture(razorpay_payment_id, payment_info.get("amount"))
                payment_info = rzp_client.payment.fetch(razorpay_payment_id)
            if payment_info.get("status") != "captured":
                return jsonify(ok=False, error="Payment is not captured yet. Do not pay again; retry verification."), 503
        except Exception as e:
            print("Razorpay payment status check failed:", e)
            return jsonify(ok=False, error="Payment status could not be confirmed yet. Do not pay again; retry verification."), 503
        notes = order_info.get("notes") or {}
        pack_id = notes.get("pack_id")
        if pack_id not in PACKS:
            return jsonify(ok=False, error="The paid order has an invalid package. Contact support."), 400
        pack = PACKS[pack_id]
        credits_to_add = pack["credits"]
        valid_days = pack["days"]
        expires_at = (time.time() + valid_days * 86400) if valid_days else None
        device_id = str(notes.get("device_id") or "").strip()
        user_email = str(notes.get("email") or "").strip().lower()
        user_name = str(notes.get("name") or "").strip()
        if not device_id and not user_email:
            return jsonify(ok=False, error="This payment is not linked to an account. Contact support; do not pay again."), 400
        user_id = re.sub(r"\W", "_", user_email) if user_email else ""
        amount_paid_inr = int(order_info.get("amount") or 0) // 100
        payment_record = {
            "order_id": razorpay_order_id,
            "payment_id": razorpay_payment_id,
            "pack_id": pack_id,
            "amount_inr": amount_paid_inr,
            "coupon_code": notes.get("coupon_code"),
            "credits": credits_to_add,
            "device_id": device_id,
            "email": user_email,
            "name": user_name,
            "timestamp": time.time(),
            "date": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        applied, already_applied, total_credits, error = db.db_apply_verified_payment(
            payment_record, [device_id, user_email], user_id=user_id, expires_at=expires_at
        )
        if not applied:
            return jsonify(ok=False, error="Payment was received, but credits could not be safely saved. Do not pay again; retry verification or contact support."), 503

        return jsonify({
            "ok": True,
            "message": ("Payment already processed." if already_applied else f"Payment of ₹{amount_paid_inr} successful! {credits_to_add} Video Exports added to your account."),
            "credits_added": 0 if already_applied else credits_to_add,
            "total_credits": total_credits,
            "payment_id": razorpay_payment_id
        })

    @app.route("/api/payment/callback", methods=["GET", "POST"])
    def payment_callback():
        """Handle Razorpay redirect callbacks using the same durable credit transaction."""
        data = request.form if request.method == "POST" else request.args
        razorpay_payment_id = data.get("razorpay_payment_id")
        razorpay_order_id = data.get("razorpay_order_id")
        error_code = data.get("error[code]") or data.get("error_code")
        if error_code:
            err_desc = data.get("error[description]") or data.get("error_description") or "Payment was cancelled or could not be completed."
            return redirect(f"/?payment_error={urllib.parse.quote(err_desc)}")

        if not razorpay_payment_id or not rzp_client or not RAZORPAY_KEY_SECRET:
            return redirect("/?payment_error=Payment+could+not+be+verified.+Do+not+pay+again;+contact+support.")

        try:
            payment_info = rzp_client.payment.fetch(razorpay_payment_id)
            if razorpay_order_id and payment_info.get("order_id") != razorpay_order_id:
                return redirect("/?payment_error=Payment+does+not+match+this+order.+Contact+support.")
            if payment_info.get("status") == "authorized":
                rzp_client.payment.capture(razorpay_payment_id, payment_info.get("amount"))
                payment_info = rzp_client.payment.fetch(razorpay_payment_id)
            if payment_info.get("status") != "captured":
                return redirect("/?payment_error=Payment+is+not+captured")
            razorpay_order_id = razorpay_order_id or payment_info.get("order_id")
            if not razorpay_order_id:
                return redirect("/?payment_error=Payment+order+could+not+be+confirmed.+Contact+support.")
            order_info = rzp_client.order.fetch(razorpay_order_id)
        except Exception as e:
            print("Razorpay callback verification failed:", e)
            return redirect("/?payment_error=Payment+verification+temporarily+failed.+Do+not+pay+again;+retry+or+contact+support.")

        notes = order_info.get("notes") or {}
        pack_id = notes.get("pack_id")
        if order_info.get("id") != razorpay_order_id or pack_id not in PACKS:
            return redirect("/?payment_error=Payment+order+details+could+not+be+confirmed.+Contact+support.")
        if not db.db_is_ready():
            return redirect("/?payment_error=Payment+received+but+credit+database+is+offline.+Do+not+pay+again;+retry+or+contact+support.")

        pack = PACKS[pack_id]
        credits_to_add = pack["credits"]
        device_id = str(notes.get("device_id") or "").strip()
        user_email = str(notes.get("email") or "").strip().lower()
        user_name = str(notes.get("name") or "").strip()
        if not device_id and not user_email:
            return redirect("/?payment_error=Payment+is+not+linked+to+an+account.+Contact+support.")
        user_id = re.sub(r"\W", "_", user_email) if user_email else ""
        amount_paid_inr = int(order_info.get("amount") or 0) // 100
        payment_record = {
            "order_id": razorpay_order_id,
            "payment_id": razorpay_payment_id,
            "pack_id": pack_id,
            "amount_inr": amount_paid_inr,
            "coupon_code": notes.get("coupon_code"),
            "credits": credits_to_add,
            "device_id": device_id,
            "email": user_email,
            "name": user_name,
            "timestamp": time.time(),
            "date": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        valid_days = pack["days"]
        expires_at = (time.time() + valid_days * 86400) if valid_days else None
        applied, _, _, _ = db.db_apply_verified_payment(
            payment_record, [device_id, user_email], user_id=user_id, expires_at=expires_at
        )
        if not applied:
            return redirect("/?payment_error=Payment+received+but+credits+are+pending.+Do+not+pay+again;+retry+or+contact+support.")
        return redirect(f"/?payment_success=true&credits={credits_to_add}&dev_id={urllib.parse.quote(device_id)}")
