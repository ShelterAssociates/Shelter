"""Independent integer-paise re-implementation of the invoice money calculation, for cross-checking."""


def half_up(n, d):
    """Round non-negative n / d to the nearest integer, halves up."""
    return (2 * n + d) // (2 * d)


def bill_paise(lines, transport_paise, loading_paise, bill_total_paise):
    """lines: list of (quantity_thousandths, rate_ten_thousandths, gst_hundredths, gst_added, house_count).
    Returns integer paise: taxable, cgst, gst, line_total (lists) and subtotal, gst_total, system_total, round_off."""
    taxable, cgst, gst, line_total = [], [], [], []
    for quantity, rate, gst_hundredths, gst_added, house_count in lines:
        line_taxable = half_up(quantity * rate, 100000)
        line_cgst = half_up(line_taxable * gst_hundredths, 20000) if gst_added else 0
        line_gst = 2 * line_cgst
        taxable.append(line_taxable)
        cgst.append(line_cgst)
        gst.append(line_gst)
        line_total.append(line_taxable + line_gst)
    subtotal = sum(taxable)
    gst_total = sum(gst)
    system_total = subtotal + gst_total + transport_paise + loading_paise
    return {
        'taxable': taxable,
        'cgst': cgst,
        'gst': gst,
        'line_total': line_total,
        'subtotal': subtotal,
        'gst_total': gst_total,
        'system_total': system_total,
        'round_off': bill_total_paise - system_total,
    }
