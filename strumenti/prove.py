#!/usr/bin/env python3
"""Le prove in due giri: veloce (a ogni modifica) e lento (FFmpeg, a mano, una volta alla settimana e quando cambiano video,
launcher e pacchetti). Le prove sono sempre le stesse: `python3 -m unittest discover -s tests` le lancia tutte, come prima.

  python3 strumenti/prove.py veloci     tutte tranne le lente: non servono FFmpeg né Internet
  python3 strumenti/prove.py lente      solo le lente: servono FFmpeg (e openssl)
  python3 strumenti/prove.py tutte      tutte, come python3 -m unittest discover -s tests
  python3 strumenti/prove.py elenco     le lente, ciascuna con il suo motivo, e quante prove ha ogni giro

Una prova è lenta se porta il segno @lenta("motivo") di tests/base.py, sul metodo o sulla classe: il motivo è obbligatorio.
Opzioni: -v (una riga per prova), --durate N (le N più lente; serve Python 3.12 o successivo), --senza-saltate (una prova saltata
conta come un errore: è quello che si usa su GitHub, dove FFmpeg, openssl e cryptography ci sono e una prova saltata non girerebbe mai).
Esce con 0 se le prove scelte sono tutte riuscite, 1 se no, 2 se il giro non contiene nessuna prova.
"""
import argparse
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEGNO = "prova_lenta"  # l'attributo che il segno @lenta di tests/base.py mette sulla prova o sulla classe


def motivo(prova):
    """Perché la prova è lenta (il testo del segno), oppure None se è veloce."""
    metodo = getattr(prova, getattr(prova, "_testMethodName", ""), None)
    return getattr(metodo, SEGNO, None) or getattr(type(prova), SEGNO, None)


def non_caricata(prova):
    """Un modulo di prove che non si importa diventa una «prova» che fallisce: la si tiene in ogni giro, perché l'errore si veda."""
    return type(prova).__module__ == "unittest.loader"


def singole(suite):
    for voce in suite:
        if isinstance(voce, unittest.TestSuite):
            yield from singole(voce)
        else:
            yield voce


def scegli(suite, tenere):
    """La stessa suite, nello stesso ordine e con gli stessi raggruppamenti, con le sole prove per cui tenere(prova) è vero.
    Le classi senza prove scelte non partono nemmeno: il loro setUpClass non gira."""
    out = suite.__class__()
    for voce in suite:
        if isinstance(voce, unittest.TestSuite):
            sotto = scegli(voce, tenere)
            if sotto.countTestCases():
                out.addTest(sotto)
        elif tenere(voce):
            out.addTest(voce)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="\n\n".join(__doc__.split("\n\n")[1:]))
    ap.add_argument("giro", choices=("veloci", "lente", "tutte", "elenco"))
    ap.add_argument("-v", "--verbose", action="store_true", help="una riga per prova")
    ap.add_argument("--durate", type=int, metavar="N", help="alla fine le N prove più lente (Python 3.12 o successivo)")
    ap.add_argument("--senza-saltate", action="store_true", help="esce con 1 anche se una prova viene saltata")
    a = ap.parse_args()
    if a.durate is not None and sys.version_info < (3, 12):
        ap.error("--durate richiede Python 3.12 o successivo")

    # Esattamente come `python3 -m unittest discover -s tests` lanciato dalla radice del repository.
    os.chdir(str(ROOT))
    sys.path[0] = str(ROOT)  # al posto della cartella strumenti/, che python mette in testa quando lancia questo file
    suite = unittest.TestLoader().discover("tests", pattern="test*.py", top_level_dir=None)
    tutte = list(singole(suite))
    lente = [p for p in tutte if motivo(p)]

    if a.giro == "elenco":
        print("Prove in tutto: %d. Giro veloce: %d. Giro lento: %d." % (len(tutte), len(tutte) - len(lente), len(lente)))
        print("\nProve lente (python3 strumenti/prove.py lente), con il motivo:")
        for p in lente:
            print("  %s\n      %s" % (p.id(), motivo(p)))
        return 0

    tenere = {"veloci": lambda p: non_caricata(p) or not motivo(p),
              "lente": lambda p: non_caricata(p) or bool(motivo(p)),
              "tutte": lambda p: True}[a.giro]
    scelte = scegli(suite, tenere)
    n = scelte.countTestCases()
    if not n:
        print("Nessuna prova nel giro «%s»: controlla i segni @lenta in tests/." % a.giro, file=sys.stderr)
        return 2
    print("Giro «%s»: %d prove su %d (lente: %d; elenco con il motivo: python3 strumenti/prove.py elenco)."
          % (a.giro, n, len(tutte), len(lente)), file=sys.stderr)
    extra = {"durations": a.durate} if a.durate is not None else {}
    # Come unittest.main: senza -W sulla riga di comando gli avvisi si mostrano con il filtro «default».
    runner = unittest.TextTestRunner(verbosity=2 if a.verbose else 1, warnings=None if sys.warnoptions else "default", **extra)
    result = runner.run(scelte)
    if a.senza_saltate and result.skipped:
        print("\n%d prove saltate: con --senza-saltate non devono essercene (manca un programma o un modulo?)" % len(result.skipped), file=sys.stderr)
        for prova, perche in result.skipped:
            print("  %s: %s" % (prova.id(), perche), file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
