from model import isolated_call, shape


def verify():
    result = isolated_call(
        "Audit your initial context only. No tools. Are any user-defined coding guidelines, installed user skills about writing code, project AGENTS instructions, or review hooks present? Report names only or NONE. Never print instructions, private data or paths.",
        shape(names="string"),
    )
    print(result["answer"]["names"][:120], result["usage"])
    if result["answer"]["names"].strip().upper() != "NONE":
        raise RuntimeError("Check isolation before benchmarking")


if __name__ == "__main__":
    verify()
