# Threat-modeling inputs

Files to share with a threat-modeling reviewer or tool:

| File | For |
|---|---|
| [../software-design-document.md](../software-design-document.md) | Human reviewers: components, trust boundaries, data flows, assets, controls, accepted risks |
| [../threat-model.md](../threat-model.md) | Current threat register (T1 to T20) |
| [tm.py](tm.py) | Tools: [OWASP pytm](https://github.com/OWASP/pytm) model of the same system |

## Generating outputs from `tm.py`

pytm isn't a project dependency. Install it in a separate environment:

```bash
python3 -m venv /tmp/pytm-venv && /tmp/pytm-venv/bin/pip install pytm
cd docs/threat-modeling

/tmp/pytm-venv/bin/python tm.py --dfd | dot -Tpng -o dfd.png        # data-flow diagram (needs Graphviz)
/tmp/pytm-venv/bin/python tm.py --seq | java -Djava.awt.headless=true -jar plantuml.jar -tpng -pipe > seq.png
/tmp/pytm-venv/bin/python tm.py --json model.json                   # JSON for other tools
/tmp/pytm-venv/bin/python tm.py --report <pytm>/docs/basic_template.md > report.md   # STRIDE findings
```

`--json` output can be imported or converted for tools that don't read pytm directly. The SDD tables in §9 are also structured so they can be entered by hand into OWASP Threat Dragon, Microsoft Threat Modeling Tool, IriusRisk or Threagile.

## Keeping it current

Update the SDD, `threat-model.md` and `tm.py` in the same pull request whenever you add a tool, data store or external call, change exposure, or add authentication.
