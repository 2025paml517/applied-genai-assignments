"""python -m registry  ->  list every prompt version in the registry."""
from .registry import PromptRegistry

registry = PromptRegistry()
print(f"{'prompt':<14} {'version':<8} {'task_type':<15} {'policy':<7} {'sha':<12} {'examples':<8} model variants")
for prompt_id in registry.list():
    for version in registry.versions(prompt_id):
        spec = registry.spec(prompt_id, version)
        print(f"{spec.id:<14} {spec.version:<8} {spec.task_type:<15} {spec.policy_version:<7} "
              f"{registry.sha(prompt_id, version):<12} {len(spec.examples):<8} {', '.join(spec.model_variants) or '-'}")
