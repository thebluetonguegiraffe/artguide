qdrant_config = {"collection": "paintings"}

api_config = {"url": "https://artguide-api.thebluetonguegiraffe.online/"}
# api_config = {"url": "http://localhost:7005"}

tts_config = {"path": "tts/models"}

# LLM backend selection. Change provider/model here to swap models without
# touching agent code. Each entry:
#   provider: "google_genai" | "mistralai" | "groq"
#   model: id for that provider
#   api_key_env: env var the api key is read from
#   structured_output_method: value passed to langchain with_structured_output
#     (function_calling for Gemini, json_schema for Mistral, json_mode for Groq).
#
# judge_ensemble.enabled routes deep-search through the 2-blind-opinions+judge
# arbitration used pre-2026-12 instead of the current single vision call. When
# None, first_vision/second_vision/judge inherit from the top-level "vision".
llm_config = {
    "vision": {
        "provider": "google_genai",
        "model": "gemini-3.5-flash-lite",
        "api_key_env": "GEMINI_API_KEY",
        "structured_output_method": "function_calling",
    },
    "description": {
        "provider": "google_genai",
        "model": "gemini-3.5-flash-lite",
        "api_key_env": "GEMINI_API_KEY",
        "structured_output_method": "function_calling",
    },
    "judge_ensemble": {
        # True  -> deep-search makes 3 calls per image (two blind vision
        #          opinions arbitrated by a judge). Higher cost, historically
        #          more robust against single-model mistakes.
        # False -> deep-search makes 1 vision call. Current default.
        "enabled": False,
        # Each of the three roles below accepts either:
        #   None -> inherit the top-level "vision" entry above (same provider,
        #           same model). Use when you just want the ensemble turned on
        #           without changing which model answers.
        #   dict -> a full model spec with the same shape as "vision"
        #           {"provider", "model", "api_key_env",
        #            "structured_output_method"}, for when you want the
        #           blinds / judge to be a different model than "vision"
        #           (e.g. two providers blind + a stronger judge, or Gemini
        #           for blinds and Groq for the judge to spread quota).
        "first_vision": None,
        "second_vision": None,
        "judge": None,
    },
}
