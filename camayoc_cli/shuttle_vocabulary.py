# Vendored from intigraph/shuttle v0.12.0
# commit 12d6ea1f0374d8de60b4d6e32e7fa44a9f52c138, shuttle/vocabulary.py.
"""Published term ownership; independent of deployment/run instance identities.

Crosswalk: https://intigraph.ai/ids/ownership.json
SHA256 a389be53b74259d0c515ff6db16d602474dc5fe38dc6cc47f0f54a2d1347d34e.
Legacy IRIs are read aliases, never a fallback owner for an unknown term.
"""
LEGACY = 'http://aegis.gastown.local/ontology/'
CORE = 'https://w3id.org/intigraph/camayoc/core/ns#'
QUIPU = 'https://w3id.org/intigraph/quipu/ns#'
_OWNERS = {**{name: QUIPU for name in (
    'WorkflowDefinition', 'WorkflowStep', 'WorkflowRun', 'TransitionEvent',
    'VerifierRegistration')}, **{name: CORE for name in (
    'hasStep', 'runOf', 'currentState', 'createdAt', 'sourceKind', 'inRun',
    'atStep', 'fromState', 'toState', 'performedBy', 'signature', 'verifier',
    'attests', 'publicKey')}}
