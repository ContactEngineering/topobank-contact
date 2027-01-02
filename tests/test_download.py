"""
The calculation steps of a contact mechanics result are stored in the order
they were computed, but appear in a download in order of increasing pressure
(issue #29).
"""

import io
import json
import zipfile

import pytest
from django.core.files.base import ContentFile
from topobank.analysis.models import Workflow
from topobank.analysis.workflows import WorkflowImplementation
from topobank.testing.factories import (SurfaceFactory, Topography2DFactory,
                                        TopographyAnalysisFactory)

from topobank_contact.workflows import BoundaryElementMethod

# Mean pressure of the steps in the order they were computed
COMPUTED_PRESSURES = [0.3, 0.1, float("nan"), 0.2, 0.1]


@pytest.fixture
def unordered_contact_analysis(user_with_plugin, settings):
    """A result whose steps were computed in non-monotonic pressure order."""
    settings.DELETE_EXISTING_FILES = True
    nb_steps = len(COMPUTED_PRESSURES)
    # The summary lists the steps in some order other than that of computation
    listed = [4, 2, 0, 3, 1]
    result = dict(
        name="topobank_contact.boundary_element_method",
        display_name="Contact mechanics",
        mean_pressures=[COMPUTED_PRESSURES[i] for i in listed],
        mean_forces=[10 * COMPUTED_PRESSURES[i] for i in listed],
        total_contact_areas=[0.01 * i for i in listed],
        mean_displacements=[float(-i) for i in listed],
        mean_gaps=[float(i) for i in listed],
        converged=[i != 2 for i in listed],
        data_paths=[f"step-{i}" for i in listed],
        alerts=[],
    )
    topography = Topography2DFactory(
        surface=SurfaceFactory(created_by=user_with_plugin)
    )
    analysis = TopographyAnalysisFactory(
        workflow_name=Workflow(name="topobank_contact.boundary_element_method").name,
        result=result,
        subject_topography=topography,
    )
    for i in range(nb_steps):
        analysis.folder.save_file(
            f"step-{i}/nc/results.nc", "der", ContentFile(f"computed {i}".encode())
        )
        analysis.folder.save_file(
            f"step-{i}/json/distributions.json", "der", ContentFile(b"{}")
        )
    return analysis


def _filenames(analysis):
    return [manifest.filename for manifest in analysis.folder.get_valid_files()]


def _check_ordered(metadata):
    # Ordered by increasing pressure, NaN last, ties in order of computation
    assert metadata["computation_steps"] == [1, 4, 3, 0, 2]
    assert metadata["mean_pressures"][:4] == [0.1, 0.1, 0.2, 0.3]
    assert metadata["mean_pressures"][4] is None
    # All per-step entries are reordered alike
    assert metadata["mean_forces"][:4] == pytest.approx([1, 1, 2, 3])
    assert metadata["total_contact_areas"] == pytest.approx(
        [0.01, 0.04, 0.03, 0.0, 0.02]
    )
    assert metadata["converged"] == [True, True, True, True, False]
    # ... and renumbered consecutively
    assert metadata["data_paths"] == [f"step-{k}" for k in range(5)]


def test_download_layout_orders_steps_by_pressure(unordered_contact_analysis):
    analysis = unordered_contact_analysis
    layout = BoundaryElementMethod.download_layout(analysis, _filenames(analysis))

    # Step directories are renamed, their files are copied as stored
    assert layout["step-1/nc/results.nc"] == ("step-0/nc/results.nc", None)
    assert layout["step-4/nc/results.nc"] == ("step-1/nc/results.nc", None)
    assert layout["step-3/json/distributions.json"] == (
        "step-2/json/distributions.json",
        None,
    )
    assert layout["step-0/nc/results.nc"] == ("step-3/nc/results.nc", None)
    assert layout["step-2/nc/results.nc"] == ("step-4/nc/results.nc", None)

    # result.json is rewritten to match
    name, content = layout["result.json"]
    assert name == "result.json"
    _check_ordered(json.loads(content))

    # The stored result is untouched
    assert analysis.result_metadata["data_paths"][0] == "step-4"


def test_download_layout_without_steps_keeps_files(unordered_contact_analysis):
    analysis = unordered_contact_analysis
    analysis.result_metadata["data_paths"] = []
    assert BoundaryElementMethod.download_layout(analysis, ["result.json"]) == {}


@pytest.mark.skipif(
    not hasattr(WorkflowImplementation, "download_layout"),
    reason="TopoBank does not let workflows lay out their downloads",
)
def test_downloaded_archive_orders_steps_by_pressure(unordered_contact_analysis):
    from topobank.analysis.export_zip import export_results_zip

    analysis = unordered_contact_analysis
    data = io.BytesIO()
    export_results_zip(data, [analysis])
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        directory = [
            name.split("/")[0] for name in archive.namelist() if "/" in name
        ][0]
        metadata = json.loads(archive.read(f"{directory}/result.json"))
        _check_ordered(metadata)
        # The numbering in the summary matches the step directories
        for k, computed in enumerate(metadata["computation_steps"]):
            assert (
                archive.read(f"{directory}/step-{k}/nc/results.nc")
                == f"computed {computed}".encode()
            )
        assert "increasing mean pressure" in archive.read("README.txt").decode()


def test_downloaded_readme_matches_the_step_numbering(unordered_contact_analysis):
    """The README describes the archive whether or not TopoBank applied the
    pressure order: without the order, result.json has no `computation_steps`
    and the steps keep the numbers they were computed with."""
    from topobank.analysis.export_zip import export_results_zip

    data = io.BytesIO()
    export_results_zip(data, [unordered_contact_analysis])
    data.seek(0)
    with zipfile.ZipFile(data) as archive:
        directory = [
            name.split("/")[0] for name in archive.namelist() if "/" in name
        ][0]
        metadata = json.loads(archive.read(f"{directory}/result.json"))
        readme = archive.read("README.txt").decode()
    # Both cases are described, and the archive tells which one applies
    assert "If 'result.json' contains the list 'computation_steps'" in readme
    assert "Without 'computation_steps'" in readme
    if "computation_steps" not in metadata:
        assert metadata["data_paths"] == unordered_contact_analysis.result_metadata[
            "data_paths"
        ]
