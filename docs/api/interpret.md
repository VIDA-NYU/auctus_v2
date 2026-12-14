# Interpret API Reference

Used by the results page to understand a natural-language search ("taxi trips
in Brooklyn since 2020 with coordinates") as a topic plus values for the
existing filters. The page keeps the query as typed in the search box, shows
the topic and the filters that were set on a line under it, and offers to
search the exact words instead. See the module notes for which queries skip
the LLM and how the answer is checked.

::: backend.api.interpret
