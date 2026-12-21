#!/usr/bin/env python3
"""Add the PDF handoff and advertise two-sided jobs on the two known HP PPDs."""
import sys
from pathlib import Path

FILTER = b'*cupsFilter: "application/pdf 0 manual_duplex.py"'
# The filter implements both bindings in software. Never request a hardware duplexer.
DUPLEX = b"""*OpenUI *Duplex/Double-Sided Printing: PickOne
*OrderDependency: 10 AnySetup *Duplex
*DefaultDuplex: None
*Duplex None/Off: ""
*Duplex DuplexNoTumble/Long Edge: ""
*Duplex DuplexTumble/Short Edge: ""
*CloseUI: *Duplex
"""


LABELS = {
    "da": ("Tosidet udskrivning", "Fra", "Lang kant", "Kort kant"),
    "de": ("Beidseitiger Druck", "Aus", "Lange Kante", "Kurze Kante"),
    "es": ("Impresión a doble cara", "Desactivada", "Borde largo", "Borde corto"),
    "fi": ("Kaksipuolinen tulostus", "Ei käytössä", "Pitkä reuna", "Lyhyt reuna"),
    "fr": ("Impression recto verso", "Désactivée", "Bord long", "Bord court"),
    "it": ("Stampa fronte/retro", "Disattivata", "Lato lungo", "Lato corto"),
    "ja": ("両面印刷", "オフ", "長辺とじ", "短辺とじ"),
    "ko": ("양면 인쇄", "끄기", "긴 쪽", "짧은 쪽"),
    "nb": ("Tosidig utskrift", "Av", "Langside", "Kortside"),
    "nl": ("Dubbelzijdig afdrukken", "Uit", "Lange zijde", "Korte zijde"),
    "pt": ("Impressão frente e verso", "Desligada", "Borda longa", "Borda curta"),
    "ru": ("Двусторонняя печать", "Выкл.", "Длинная сторона", "Короткая сторона"),
    "sv": ("Dubbelsidig utskrift", "Av", "Långsida", "Kortsida"),
    "zh_CN": ("双面打印", "关闭", "长边", "短边"),
    "zh_TW": ("雙面列印", "關閉", "長邊", "短邊"),
}


def patch(queue, data):
    if queue == "HP_LaserJet_CP1525N" and b"CP1520" in data and b'0 hpps"' in data:
        if b"*OpenUI *Duplex/" not in data:
            marker = b"*OpenGroup: HPFinishingPanel/"
            if marker not in data:
                raise ValueError("Unexpected CP1520 PPD")
            keys = ("Translation Duplex", "Duplex None", "Duplex DuplexNoTumble", "Duplex DuplexTumble")
            translations = "".join(
                f'*{language}.{key}/{label}: ""\n'
                for language, labels in LABELS.items() for key, label in zip(keys, labels)
            )
            data = data.replace(marker, DUPLEX + translations.encode() + marker, 1)
    elif queue == "HP_Laserjet_2100TN" and b"2100" in data and b'0 hpcups"' in data:
        if b"*DefaultOptionDuplex: False" not in data:
            raise ValueError("This queue has a hardware duplexer configured")
    else:
        raise ValueError(f"Unrecognized HP driver for {queue}")
    if b"*cupsFilter2:" in data or b"*DefaultDuplex: None" not in data:
        raise ValueError("Expected the original simplex-default HP driver")
    if FILTER not in data:
        data = data.replace(b"*cupsFilter:", FILTER + b"\n*cupsFilter:", 1)
    return data


if __name__ == "__main__":
    queue, source, output = sys.argv[1:]
    Path(output).write_bytes(patch(queue, Path(source).read_bytes()))
