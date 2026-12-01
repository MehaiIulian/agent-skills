"""Shipping cost calculation (legacy)."""


def shipping_cost(region, weight_kg, express=False):
    if region == "EU":
        if express:
            if weight_kg <= 1:
                return 12.0
            else:
                return 12.0 + (weight_kg - 1) * 4.0
        else:
            if weight_kg <= 1:
                return 5.0
            else:
                return 5.0 + (weight_kg - 1) * 2.0
    elif region == "US":
        if express:
            if weight_kg <= 1:
                return 15.0
            else:
                return 15.0 + (weight_kg - 1) * 5.0
        else:
            if weight_kg <= 1:
                return 7.0
            else:
                return 7.0 + (weight_kg - 1) * 2.5
    elif region == "ASIA":
        if express:
            if weight_kg <= 1:
                return 20.0
            else:
                return 20.0 + (weight_kg - 1) * 6.0
        else:
            if weight_kg <= 1:
                return 9.0
            else:
                return 9.0 + (weight_kg - 1) * 3.0
    else:
        raise ValueError("unknown region: " + str(region))
