"""Names used by current correction records and read-only archive compatibility.

Older names remain explicit here so previously saved models and corrected
caches keep their exact provenance checks without being rewritten.
"""

SCHEMA = "BF_free_consensus/1"
NATIVE_CONTRACT = "BF-free-consensus-native-sampled-T-P-spaced-A-then-box-mean"

QHD_2D_AFFINE_SCHEMA = "BF_free_qhd_2d_affine/1"
QHD_2D_AFFINE_NATIVE_CONTRACT = (
    "BF-free-qhd-2d-affine-native-c2-spline-pedestal-then-box-mean"
)

_CONSENSUS_CONTRACTS = {
    SCHEMA: {
        "method": "consensus",
        "display_name": "Consensus",
        "native_contract": NATIVE_CONTRACT,
    },
    "BF_free_consensus_rank1/1": {
        "method": "consensus_rank1",
        "display_name": "Consensus rank-1",
        "native_contract": "BF-free-consensus-rank1-native-sampled-T-P-spaced-A-then-box-mean",
    },
}
SUPPORTED_SCHEMAS = frozenset(_CONSENSUS_CONTRACTS)

_CONTRACTS = {
    **_CONSENSUS_CONTRACTS,
    QHD_2D_AFFINE_SCHEMA: {
        "method": "qhd_2d_affine",
        "algorithm": "qhd_2d_affine",
        "display_name": "2D Quadrature Harmonic + Pedestal",
        "native_contract": QHD_2D_AFFINE_NATIVE_CONTRACT,
    },
}
ALL_BFFREE_SCHEMAS = frozenset(_CONTRACTS)


def contract_for_schema(schema):
    return _CONTRACTS[schema]
