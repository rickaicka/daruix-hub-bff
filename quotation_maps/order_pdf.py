from datetime import date, datetime
from decimal import Decimal, localcontext
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

ASSETS = Path(__file__).resolve().parents[1] / "memorando_remessas" / "assets"
RED = "#AA2034"
INK = "#222533"


def number(value, minimum=0):
    value = Decimal(str(value or 0))
    whole, _, fraction = format(value, ",f").partition(".")
    fraction = fraction.rstrip("0").ljust(minimum, "0")
    return whole.replace(",", ".") + ("," + fraction if fraction else "")


def money(value):
    return "R$ " + number(value, 2)


def date_br(value):
    """Format a stored ISO date for display, preserving empty/legacy values."""
    if not value:
        return ""
    if isinstance(value, (date, datetime)):
        return value.strftime("%d/%m/%Y")
    try:
        return date.fromisoformat(str(value)).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def address_text(address):
    if not address:
        return ""
    return ", ".join(filter(None, (address.street, address.number, address.complement,
                                   address.district, address.city, address.state, address.postal_code)))


def proposal_addresses(proposal):
    party = proposal.party
    billing = party.addresses.filter(is_active=True, label__iexact="Cobrança").first()
    primary = party.addresses.filter(is_active=True, is_primary=True).first()
    details = proposal.commercial_details or {}
    invoice = details.get("billing") or {}
    collection = details.get("collection") or {}
    delivery = details.get("delivery") or {}
    instructions = details.get("instructions") or {}

    def lines(*values):
        return "\n".join(str(value).strip() for value in values if value and str(value).strip())

    def location(group, fallback=""):
        return lines(group.get("address") or fallback,
                     " · ".join(filter(None, (group.get(k) for k in ("district", "city", "state", "postal_code")))))

    return dict(invoice=lines(invoice.get("legal_name") or party.legal_name,
                              invoice.get("document") or party.document,
                              invoice.get("state_registration") or party.state_registration,
                              location(invoice, address_text(primary)), instructions.get("billing")),
                billing=lines(location(collection, address_text(billing)), collection.get("email"),
                              collection.get("phone"), instructions.get("collection")),
                delivery=lines(location(delivery, address_text(proposal.work_address)), delivery.get("contact"),
                               delivery.get("phone"), delivery.get("reference"), instructions.get("delivery")))


def order_context(order):
    from django.utils import timezone
    quotation = order.quotation_map
    requisition = quotation.requisition if quotation else None
    proposal = order.proposal
    issuer = order.issuer or (quotation.buyer if quotation else None)
    supplier = order.supplier_snapshot
    terms = order.terms
    instructions = (proposal.commercial_details or {}).get("instructions") or {}
    defaults = proposal_addresses(proposal)
    reference = f"{proposal.code}  ·  {quotation.code}  ·  {requisition.number}" if quotation else f"{proposal.code}  ·  OC avulsa"
    if getattr(order, 'revision', 1) > 1:
        reference += f"  ·  Revisão {order.revision:02}"
    custom = terms.get("addresses", {})
    return dict(code=order.code, date=timezone.localdate(order.created_at).strftime("%d/%m/%Y"),
                work=proposal.work_name, reference=reference,
                invoice=custom.get("invoice") or defaults["invoice"],
                billing=custom.get("billing") or defaults["billing"],
                delivery=custom.get("delivery") or defaults["delivery"],
                supplier_address=supplier.get("address") or order.supplier.address,
                observations=instructions.get("other"),
                supplier=supplier, terms=terms, lines=order.lines, total=order.total,
                buyer=getattr(issuer, "name", "") or getattr(issuer, "username", ""),
                contract=getattr(order.labor_contract, "number", ""),
                deadline=order.promised_delivery_at.strftime("%d/%m/%Y") if order.promised_delivery_at else "")


def render(data):
    fonts = ["Quicksand-Regular", "Quicksand-Bold", "ScienceGothic-Bold"]
    for name in fonts:
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(ASSETS / "fonts" / (name + ".ttf"))))
    stream = BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=32, rightMargin=32,
                            topMargin=75, bottomMargin=43, title="Ordem de compra " + data["code"])
    width = doc.width - 12

    def p(value, font=0, size=9, color=INK, align=0):
        style = ParagraphStyle("oc", fontName=fonts[font], fontSize=size, leading=size+3,
                               textColor=colors.HexColor(color), alignment=align)
        return Paragraph(escape(str(value or "—")).replace("\n", "<br/>"), style)

    def grid(rows, widths, extra=(), header=0):
        return LongTable(rows, colWidths=[width*x for x in widths], repeatRows=header,
                         splitInRow=1, style=TableStyle([
                             ("VALIGN", (0,0), (-1,-1), "TOP"),
                             ("TOPPADDING", (0,0), (-1,-1), 5),
                             ("BOTTOMPADDING", (0,0), (-1,-1), 5), *extra]))

    def page(canvas, doc):
        w,h = A4
        canvas.setFillColor(colors.HexColor(INK))
        canvas.setFont(fonts[1],11)
        logo = Path(__file__).resolve().parent / "assets" / "logo_horizontal.png"
        canvas.drawImage(str(logo), 38, h-57, 154, 35, preserveAspectRatio=True, anchor="w")
        canvas.drawRightString(w-38,h-26,"Ordem de compra")
        canvas.setFont(fonts[2],21)
        canvas.drawRightString(w-38,h-52,data["code"])
        canvas.setFont(fonts[0],9)
        canvas.drawRightString(w-38,h-67,data["date"])
        canvas.setFont(fonts[0],8)
        canvas.drawString(38,22,"Daruix Engenharia   /   "+data["code"])
        canvas.drawRightString(w-38,22,f"Página {doc.page}")

    s, terms = data["supplier"], data["terms"]
    story = [p("OBRA",1,8,RED),p(data["work"],1,10),p(data["reference"],0,8),Spacer(1,12)]
    def field(label, value):
        return [p(label,1,8,RED),p(value)]
    left = []
    for title, key in (("Faturamento", "invoice"), ("Cobrança", "billing"), ("Entrega", "delivery")):
        if left:
            left.append(HRFlowable(width="100%", thickness=.5, color=colors.lightgrey, spaceBefore=5, spaceAfter=5))
        left.extend(field(title, data[key]))
    right = field("Fornecedor", s.get("name"))
    for label, value in (("CPF / CNPJ", s.get("document")), ("Endereço", data["supplier_address"]),
                         ("Contato", " · ".join(filter(None, (s.get("contact"), s.get("phone"), s.get("email"))))),
                         ("Condições de pagamento", terms.get("payment")), ("Prazo de entrega", terms.get("delivery")),
                         ("Previsão de entrega", data["deadline"])):
        if value:
            right.extend(field(label, value))
    story.extend([grid([[left, right]], [.5, .5], [("GRID",(0,0),(-1,-1),.5,colors.lightgrey)]), Spacer(1,12)])
    rows = [[p(t,1,8,"#FFFFFF") for t in ["Item","Qtd.","Un.","Descrição","Unitário","Subtotal"]]]
    for i,line in enumerate(data["lines"],1):
        details = [line["description"]]
        details.extend(str(line[k]) for k in ("brand","notes","quote_notes") if line.get(k))
        if line.get("period"):
            details.append(f"Período: {line['period']} {line.get('period_unit','')}")
        for tax, label in (("icms", "ICMS incluso"), ("ipi", "IPI adicional")):
            if Decimal(str(line.get(tax + "_rate") or 0)):
                details.append(f"{label}: {number(line[tax + '_rate'])}% · {money(line.get(tax + '_value'))}")
        rows.append([p(i),p(number(line["quantity"])),p(line["unit"]),p("\n".join(details)),
                     p(money(line["unit_price"]),0,8,align=2),p(money(line["total"]),1,8,align=2)])
    story.extend([grid(rows,[.07,.09,.075,.445,.15,.17],[
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor(INK)),
        ("LINEBELOW",(0,1),(-1,-1),.3,colors.lightgrey)],1),Spacer(1,8)])
    with localcontext() as ctx:
        ctx.prec = 64
        subtotal=sum(Decimal(str(line["total"])) for line in data["lines"])
    for label,value in [("Subtotal dos itens",subtotal),("Frete",terms.get("freight")),
                        ("Desconto",terms.get("discount")), ("Outros impostos / despesas" if terms.get("calculation_version") == "ITEM_TAX_V1" else "Outras despesas",terms.get("other")), ("IPI adicional",terms.get("ipi"))]:
        if label in ("Outros impostos / despesas", "Outras despesas", "IPI adicional") and value is None:
            continue
        story.append(grid([[p(label,align=2),p(money(value),align=2)]],[.75,.25]))
    story.append(grid([[p("Total da ordem",1,11,"#FFFFFF"),p(money(data["total"]),2,11,"#FFFFFF",2)]],
                      [.65,.35],[("BACKGROUND",(0,0),(-1,-1),colors.HexColor(RED))]))
    for label,value in [("Observações da PC",data.get("observations")),("Observações",terms.get("notes")), ("ICMS informado (incluso nos preços)", money(terms["icms"]) if terms.get("icms") else ""), ("CNO",terms.get("cno")), ("Garantia",terms.get("warranty")), ("Medição",terms.get("measurement")), ("Vencimento",date_br(terms.get("due_date"))), ("Horário de entrega",terms.get("delivery_time")),("Comprador",data["buyer"]),("Contrato",data["contract"])]:
        if value:
            story.extend([Spacer(1,8),*field(label,value)])
    doc.build(story,onFirstPage=page,onLaterPages=page)
    return stream.getvalue()
