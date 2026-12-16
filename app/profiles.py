"""Hardware defaults for the Jetson Orin Nano 8 GB build of RazaAI."""

from dataclasses import dataclass

from .personality import MODEL_PERSONA


@dataclass(frozen=True)
class RuntimeProfile:
    name: str
    model: str
    code_model: str
    context: int
    batch: int
    base_model: str
    # Largest estimated weight size the device can hold next to the OS,
    # Python, the embedding model and an 8K q8_0 KV cache (7.3 GiB usable).
    max_weight_bytes: int
    # Default thinking mode. Hidden reasoning roughly doubles answer latency on
    # the Orin Nano, so the Jetson answers directly unless RAZAAI_THINK says so.
    think: str = "off"

    @property
    def code_base(self) -> str:
        return self.base_model

    def modelfile(self, source: str, *, coding: bool = False) -> str:
        """Build an Ollama model definition with this profile's memory limits.

        The model's own chat template is inherited from ``source``: a custom
        TEMPLATE would break native tool calling, so none is written here.
        """
        if any(c in source for c in '\n\r'):
            raise ValueError('Model source must fit on one line')
        purpose = ('Propose code changes in the format requested by the application. '
                   'You cannot execute commands or write files. Never claim a test passed without supplied evidence.'
                   if coding else 'Answer clearly and concisely. Never invent tool results or observations.')
        return (f'FROM {source}\nPARAMETER num_ctx {self.context}\n'
                f'PARAMETER num_batch {self.batch}\nPARAMETER temperature {0.2 if coding else 0.6}\n'
                f'SYSTEM """{MODEL_PERSONA}\n{purpose}"""\n')


JETSON = RuntimeProfile(
    name="jetson",
    model="raza",
    # One model serves chat and code. Two tags of the same weights forced a
    # full unload and reload on every switch in an 8 GB unified memory pool.
    code_model="raza",
    context=8192,
    batch=256,
    base_model="hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M",
    max_weight_bytes=4_600_000_000,
)

PROFILES = {"jetson": JETSON}
# Older launchers and service files set RAZAAI_PROFILE=8g.
_ALIASES = {"8g": "jetson", "": "jetson"}


def get_profile(name: str | None = None) -> RuntimeProfile:
    key = _ALIASES.get(str(name or "").strip().casefold(), str(name or "").strip().casefold())
    try:
        return PROFILES[key]
    except KeyError:
        raise ValueError("RAZAAI_PROFILE must be 'jetson'") from None
