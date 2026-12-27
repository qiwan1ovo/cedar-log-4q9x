"""Public Canopy Ink CLI and compatibility exports for offline field workflows."""
import argparse
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from xml.etree import ElementTree as ET

sys.dont_write_bytecode = True
# Support direct execution, runpy and importlib loaders without installing a package.
_engine = str(Path(__file__).resolve().parent)
if _engine not in sys.path:
    sys.path.insert(0, _engine)

import audit_render
import series_edition
from ink_common import (CSS_COLORS, QUEUE, SCHEMA, SWATCHES, contract, delivery, digest,
                        encode, inventory, load, local, require, save, svg_source)
from plan_config import (asset_source, complete_series, discover, merge, normalize_plan,
                         prepare, resolve_panel, series_plan, validate)
from style_engine import (bind_series, effective_style, fraction, freeze_style, layered_alpha,
                          series_style)
from svg_pipeline import (PortableCanvas, bind_slots, count_assets,
                          scientific_fingerprint, validate_uses)
from audit_render import (approved_image, bind_publication, browser_page, browser_proofs,
                          cairo_png, caption_text, count_issues, evidence, librsvg_png, mupdf_png,
                          proof_pdf, renderer_copy, replay_script, resvg_png, restore_if_worse, sheet_names, svg_view,
                          valid_preview)
from series_edition import (drawing_tasks, inspect_series, needs, panel_requests, pending_figures,
                            publication_names, submissions)


@contextmanager
def canvas(base, inputs, styles):
    """Legacy canvas context. All vector operations now use the Python pipeline."""
    yield PortableCanvas()


def svg_proofs(drawings, browser):
    # Keep the public renderer hooks replaceable by offline deployments.
    return audit_render.svg_proofs(drawings, browser, (mupdf_png, cairo_png, resvg_png, librsvg_png))


def _render(drawings):
    return svg_proofs(drawings, browser_proofs)


def execute(args):
    return series_edition.execute(args, _render)


def compose(page, raw, work, src, styles, spec, wanted, task):
    return series_edition.compose(page, raw, work, src, styles, spec, wanted, task, _render)[:5]


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "--inspect":
        argv[0] = "inspect"
    elif argv and argv[0].split("=")[0] == "--finalize-values":
        argv.insert(0, "finalize")
    parser = argparse.ArgumentParser(description="Unify a crop diagram series and verify the delivered SVGs.",
                                     allow_abbrev=False)
    parser.add_argument("step", choices=("inspect", "init", "build", "run", "verify", "finalize"))
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    parser.add_argument("--spec", "--plan", type=Path)
    parser.add_argument("--finalize-values", type=Path)
    args = parser.parse_args(argv)
    try:
        return delivery.dispatch(args, execute, inspect_series)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ET.ParseError, OverflowError) as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.step in ("verify", "finalize") else 2


if __name__ == "__main__":
    sys.exit(main())
