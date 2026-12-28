from __future__ import annotations

SAMPLE_PHOTOS = {
    "cracked-mug": {
        "id": "cracked-mug",
        "label": "Cracked Ceramic Mug",
        "badge": "Clear Damage",
        "filename": "cracked-mug.jpg",
        "sku_code": "SKU-MUG-CER-02",
        "sku_title": "Nordic Matte White Ceramic Coffee Mug 350ml",
        "claimed_reason": "Arrived damaged / broken",
        "customer_note": "Opened the parcel and the mug has a long vertical crack down the side and a chip on the rim.",
        "item_value_eur": 24.00,
    },
    "pristine-sneaker": {
        "id": "pristine-sneaker",
        "label": "Intact Sneaker (Claimed Torn)",
        "badge": "Mismatch Check",
        "filename": "pristine-sneaker.jpg",
        "sku_code": "SKU-SNK-WHT-42",
        "sku_title": "Minimalist White Leather Low-Top Sneaker EU 42",
        "claimed_reason": "Defective / sole detached",
        "customer_note": "The sole is completely torn off and leather is ripped across the toe box, requesting free return label.",
        "item_value_eur": 139.00,
    },
    "blurry-box": {
        "id": "blurry-box",
        "label": "Blurry Dark Closed Box",
        "badge": "Photo Quality Gate",
        "filename": "blurry-box.jpg",
        "sku_code": "SKU-LAMP-GLS-07",
        "sku_title": "Ribbed Glass Table Lamp — Warm Brass Base",
        "claimed_reason": "Arrived damaged / shattered",
        "customer_note": "Glass shade arrived cracked inside the parcel.",
        "item_value_eur": 68.00,
    },
}

# Properly RFC-4180 quoted fields (zero unquoted commas)
SAMPLE_RETURNS_CSV = """order_id,sku,product_title,return_reason,customer_comment,item_value_eur
#10481,SKU-LINEN-SHIRT-M,"Organic Linen Overshirt — Sand M","Changed mind","Seam under the left arm split open after the first cold wash — fabric feels way thinner than photos.",79.00
#10482,SKU-LINEN-SHIRT-M,"Organic Linen Overshirt — Sand M","Size too small","Chest runs two sizes smaller than your size chart says and two buttons were loose out of the bag.",79.00
#10483,SKU-LINEN-SHIRT-M,"Organic Linen Overshirt — Sand M","Changed mind","Stitching at the collar unraveled before I even wore it outside. Disappointing quality.",79.00
#10484,SKU-LINEN-SHIRT-M,"Organic Linen Overshirt — Sand M","Size too small","Shoulder seam ripped trying it on — measurements on the product page are off by 4 cm.",79.00
#10485,SKU-LINEN-SHIRT-M,"Organic Linen Overshirt — Sand M","Other","Nice cut but the pocket seam arrived half unstitched.",79.00
#10486,SKU-CERAMIC-MUG-02,"Nordic Matte Ceramic Mug 350ml","Arrived damaged","Handle snapped off in transit — zero bubble wrap around the mug inside the mailer.",24.00
#10487,SKU-CERAMIC-MUG-02,"Nordic Matte Ceramic Mug 350ml","Arrived damaged","Hairline crack down the side on delivery. Cardboard box was crushed on one corner.",24.00
#10488,SKU-CERAMIC-MUG-02,"Nordic Matte Ceramic Mug 350ml","Arrived damaged","Chipped rim right out of the box. Needs better inner padding.",24.00
#10489,SKU-MERINO-KNIT-L,"Merino Crewneck Sweater — Navy L","Defective / damaged","Nothing actually wrong with it just decided I prefer the charcoal color instead of navy.",129.00
#10490,SKU-MERINO-KNIT-L,"Merino Crewneck Sweater — Navy L","Defective / damaged","Doesn't match my coat and I did not want to pay the 6.90 return shipping fee.",129.00
#10491,SKU-MERINO-KNIT-L,"Merino Crewneck Sweater — Navy L","Wrong item sent","Ordered Navy L and received Navy L but it's a bit itchier than I expected so sending back.",129.00
#10492,SKU-MERINO-KNIT-L,"Merino Crewneck Sweater — Navy L","Defective / damaged","Ordered two sizes to compare at home — keeping Medium and returning Large.",129.00
#10493,SKU-CANVAS-TOTE-01,"Heavyweight Canvas Weekender Tote","Changed mind","Decided to go with a backpack instead. Bag itself looks great and well made.",64.00
#10494,SKU-CANVAS-TOTE-01,"Heavyweight Canvas Weekender Tote","Arrived too late","Bought as a birthday gift and parcel arrived after the weekend.",64.00
#10495,SKU-CANVAS-TOTE-01,"Heavyweight Canvas Weekender Tote","Changed mind","Color is accurate and quality is solid, just larger than I need for daily commute.",64.00
#10496,SKU-SNK-WHT-42,"Minimalist White Leather Sneaker EU 42","Size too small","Usually EU 42 fits me fine but the toe box is narrow; exchanging for EU 43.",139.00
#10497,SKU-SNK-WHT-42,"Minimalist White Leather Sneaker EU 42","Defective / damaged","Wore them to a wedding Friday night and realized they are not my style.",139.00
#10498,SKU-SNK-WHT-42,"Minimalist White Leather Sneaker EU 42","Size too small","Length is right, just slightly tight on the instep. Returning unworn.",139.00
"""
