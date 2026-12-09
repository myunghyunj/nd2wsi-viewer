"""Names used by current correction records and read-only archive compatibility.

Older names remain explicit here so previously saved models and corrected
caches keep their exact provenance checks without being rewritten.
"""

SCHEMA = "BF_free_consensus/1"
NATIVE_CONTRACT = "BF-free-consensus-native-sampled-T-P-spaced-A-then-box-mean"

QHD_2D_AFFINE_SCHEMA = "BF_free_qhd_2d_affine/1"
BASIC_2D_MODULATED_SCHEMA = "BF_free_basic_2d_modulated/1"
VARIATIONAL_LOG_GSR_SCHEMA = "BF_free_variational_log_gsr/1"

DEFAULT_CANDIDATE_ALGORITHM = "qhd_2d_affine"
CANDIDATE_ALGORITHMS = (
    "qhd_2d_affine",
    "basic_2d_modulated",
    "variational_log_gsr",
)
VALID_BFFREE_ALGORITHMS = ("consensus", *CANDIDATE_ALGORITHMS)

_CONSENSUS_CONTRACTS = {
    SCHEMA: {
        "method": "consensus",
        "algorithm": "consensus",
        "slug": "",
        "display_name": "Consensus",
        "native_contract": NATIVE_CONTRACT,
    },
    "BF_free_consensus_rank1/1": {
        "method": "consensus_rank1",
        "algorithm": "consensus",
        "slug": "",
        "display_name": "Consensus rank-1",
        "native_contract": "BF-free-consensus-rank1-native-sampled-T-P-spaced-A-then-box-mean",
    },
}

_CANDIDATE_CONTRACTS = {
    QHD_2D_AFFINE_SCHEMA: {
        "method": "qhd_2d_affine",
        "algorithm": "qhd_2d_affine",
        "slug": "qhd-2d",
        "short_label": "1 · 2D Quadrature Phase + Dark Offset",
        "display_name": "1 · 2D Quadrature Phase + Dark Offset (Recommended)",
        "description": (
            "Tracks local stage tilt/backlash and 2D tile seams with sCMOS "
            "dark-pedestal restoration, 32-px sinc deconvolution, and C2 splines."
        ),
        "recommended": True,
        "native_contract": "BF-free-2d-qhd-waveform-locked-c2-spline-affine-pedestal-then-box-mean",
    },
    BASIC_2D_MODULATED_SCHEMA: {
        "method": "basic_2d_modulated",
        "algorithm": "basic_2d_modulated",
        "slug": "basic-2d",
        "short_label": "2 · 2D Virtual-Tile BaSiC + Envelope",
        "display_name": "2 · 2D Virtual-Tile BaSiC + Spatial Envelope",
        "description": (
            "Non-parametric 2D DCT flat-field and dark-field tile profile "
            "(Peng et al. BaSiC) with phase alignment and C2 spatial modulation."
        ),
        "recommended": False,
        "native_contract": "BF-free-2d-virtual-tile-basic-c2-modulated-affine-pedestal-then-box-mean",
    },
    VARIATIONAL_LOG_GSR_SCHEMA: {
        "method": "variational_log_gsr",
        "algorithm": "variational_log_gsr",
        "slug": "log-gsr",
        "short_label": "3 · Variational Log-GSR / VSNR",
        "display_name": "3 · Variational Log-GSR / Anisotropic VSNR",
        "description": (
            "Local primal-dual directional log-shading decomposition "
            "(Escande/Rottmayer) for irregular, aperiodic, or drifting bands."
        ),
        "recommended": False,
        "native_contract": "BF-free-variational-log-gsr-c2-spline-affine-pedestal-then-box-mean",
    },
}

_CONTRACTS = {**_CONSENSUS_CONTRACTS, **_CANDIDATE_CONTRACTS}
SUPPORTED_SCHEMAS = frozenset(_CONSENSUS_CONTRACTS)
CANDIDATE_SCHEMAS = frozenset(_CANDIDATE_CONTRACTS)
ALL_BFFREE_SCHEMAS = SUPPORTED_SCHEMAS | CANDIDATE_SCHEMAS

SCHEMA_BY_ALGORITHM = {
    "consensus": SCHEMA,
    "qhd_2d_affine": QHD_2D_AFFINE_SCHEMA,
    "basic_2d_modulated": BASIC_2D_MODULATED_SCHEMA,
    "variational_log_gsr": VARIATIONAL_LOG_GSR_SCHEMA,
}


def contract_for_schema(schema):
    return _CONTRACTS[schema]


def algorithm_for_schema(schema):
    contract = _CONTRACTS.get(schema)
    return contract["algorithm"] if contract is not None else None


def slug_for_schema(schema):
    contract = _CONTRACTS.get(schema)
    return contract["slug"] if contract is not None else ""


def catalog_for_ui():
    return [
        {
            "id": alg_id,
            "schema": SCHEMA_BY_ALGORITHM[alg_id],
            "slug": _CONTRACTS[SCHEMA_BY_ALGORITHM[alg_id]]["slug"],
            "short_label": _CONTRACTS[SCHEMA_BY_ALGORITHM[alg_id]]["short_label"],
            "title": _CONTRACTS[SCHEMA_BY_ALGORITHM[alg_id]]["display_name"],
            "description": _CONTRACTS[SCHEMA_BY_ALGORITHM[alg_id]]["description"],
            "recommended": _CONTRACTS[SCHEMA_BY_ALGORITHM[alg_id]]["recommended"],
        }
        for alg_id in CANDIDATE_ALGORITHMS
    ]

