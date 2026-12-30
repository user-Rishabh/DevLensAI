# Ranking weights configuration for Issue-to-Code Guide
# These weights balance structural import distance, temporal git commit co-evolution,
# and lexical/semantic search relevance. They will be calibrated in Phase 7 evaluations.

WEIGHT_GRAPH_DEPTH: float = 0.4
WEIGHT_COCHANGE: float = 0.4
WEIGHT_SEMANTIC: float = 0.2

# Hidden coupling thresholds
# Files co-changing frequently with seeds but having 0 import graph links
MIN_HIDDEN_COUPLING_TOGETHER: int = 3
MIN_HIDDEN_COUPLING_CONFIDENCE: float = 0.3

# Reverse BFS blast radius exploration ceiling
MAX_BLAST_RADIUS_DEPTH: int = 3
