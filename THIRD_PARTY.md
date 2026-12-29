# Source and dependency notices

This project adapts Google's [custom-openai sample](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3/sample_submissions/custom-openai) and shared task bridge at `40357c967e22240509792623c54ffd4a61e044d3` under Apache-2.0. The initial Git history contains the [Hermes starter wrapper](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3/sample_submissions/hermes-opus). See [NOTICE](NOTICE) for changes and [LICENSE](LICENSE) for terms.

Libraries are installed separately from `requirements.txt` or `requirements-dev.txt`. No third-party wheels, model weights, fonts or gated project materials are bundled in the entry. This inventory summarizes direct dependencies using distribution metadata. Consult each distribution's license files for complete terms and retained notices, including any native libraries it contains.

| Runtime package | Version | Declared license or notice |
| --- | --- | --- |
| openai | 3.26.1 | Apache-2.0 |
| httpx2 | 2.18.4 | BSD-3-Clause AND MIT |
| websockets | 15.0.1 | BSD-3-Clause |
| openpyxl | 3.1.5 | MIT |
| python-docx | 1.2.0 | MIT |
| defusedxml | 0.7.1 | PSF license |
| Pillow | 12.1.1 | MIT-CMU |
| pypdf | 6.8.0 | BSD-3-Clause |
| IfcOpenShell | 0.8.5 | LGPL-3.0 or later, per classifier |
| ezdxf | 1.4.5 | MIT |
| pypdfium2 | 5.16.1 | BSD-3-Clause and Apache-2.0 terms, see bundled PDFium notices |

| Development package | Version | Declared license |
| --- | --- | --- |
| pytest | 9.0.2 | MIT |
| pytest-asyncio | 1.3.0 | Apache-2.0 |
| Ruff | 0.15.0 | MIT |
| PyYAML | 6.0.3 | MIT |
| fpdf2 | 2.8.6 | LGPL-3.0-only |

Transitive versions and platform markers are in the two pinned installation lists. The official PLE evaluator, Docker, Harbor and a compatible model service are separate operator prerequisites. Their terms and the dataset access conditions remain independent. The offline tests generate original synthetic files locally. Model names denote compatibility targets only.
