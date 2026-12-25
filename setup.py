#!/usr/bin/env python

"""The setup script."""
from setuptools import setup, find_packages

with open("README.md", encoding="utf-8") as readme_file:
    readme = readme_file.read()

with open("requirements.txt", encoding="utf-8") as requirements_file:
    requirements = requirements_file.read().splitlines()

setup_requirements = [
    "pytest-runner",
]

test_requirements = [
    "pytest>=3",
]


setup(
    author="Noah Pflugradt",
    author_email="n.pflugradt@fz-juelich.de",
    python_requires=">=3.12",
    classifiers=[
        "Development Status :: 2 - Pre-Alpha",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Natural Language :: English",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.12",
    ],
    description="ETHOS.HiSim is a house infrastructure simulator",
    entry_points={
        "console_scripts": [
            "hisim=hisim.cli:main",
        ],
    },
    install_requires=requirements,
    extras_require={
        # Kept for backward compatibility ('pip install -e .[hpc]'); the REST HPC
        # harness dependencies now ship in requirements.txt / install_requires.
        "hpc": [],
    },
    license="MIT license",
    long_description=readme,
    long_description_content_type="text/markdown",
    package_data={
        "hisim": [
            "inputs/*",
            # The commit the image was built from, baked in by the Dockerfile (todo H6) so a
            # container that is not a git checkout can still say which code produced a result.
            "COMMIT",
            # Data files of the lifecycle cost engine (roadmap/cost_spec.md §3.5, §5.2):
            "cost_database/*.json",
            "cost_database/tariffs/*.json",
            "cost_database/estimates/*.json",
            "cost_database/spot_series/*.csv",
            "subsidy_catalog/*.json",
            # JSON Schema of the energy-system file format, which editors bind to:
            "energy_system_v3.schema.json",
            # and of the assembly file beside it (assemblies_spec.md §13.1):
            "assembly_v4.schema.json",
            # JSON Schema of economics_result.json, which the staged evaluator validates every
            # document it writes against and which the frontend binds to:
            "economics/economics_result.schema.json",
            # and the English name tables every input listed in that document and in result.json is labelled from:
            "economics/input_names.json",
            # The colours and layout of the energy balance's Sankey diagram:
            "postprocessing/energy_balance/figure/sankey_style.yaml",
            # The two logos on the first page of the PDF report:
            "postprocessing/report/*.jpg",
            "postprocessing/report/*.png",
            # Vendored RenoVisor API contract, the one list of what the translator accepts
            # without acting on it, and the page of usage the image ships beside them:
            "renovisor/contract/*.yaml",
            "renovisor/contract/*.json",
            # the contract's inventory resolver, vendored byte for byte under a name no linter reads:
            "renovisor/contract/*.vendored",
            "renovisor/not_implemented_yet.yaml",
            "renovisor/how_to_use.md",
            # HiSim's envelope prices for measures neither the request nor the materials team prices:
            "renovisor/envelope_cost_overlay.yaml",
            # and how those prices, and the request's, grow with the thickness of the layer:
            "renovisor/insulation_price_growth.yaml",
            # The TABULA-code -> measure mapping the refurbishment-variants document is built from,
            # and the interface bundle: the specs and schemas of the interfaces HiSim owns.
            "renovisor/tabula_measures.yaml",
            "renovisor/interface/*.md",
            "renovisor/interface/*.json",
            # The site templates a renovated house is put together from:
            "renovisor/sites/*.yaml",
        ]
    },
    include_package_data=True,
    keywords="hisim",
    name="hisim",
    packages=find_packages(include=["hisim", "hisim.*"]),
    setup_requires=setup_requirements,
    test_suite="tests",
    tests_require=test_requirements,
    url="https://github.com/FZJ-IEK3-VSA/HiSim",
    version="1.2.4",
    zip_safe=False,
)
