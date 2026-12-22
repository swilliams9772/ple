"""Provider retry hints: honor short ones, stop at once on a daily quota."""

import json
import os
import sys
import unittest

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import llm  # noqa: E402

DAILY = json.dumps([{"error": {"code": 429, "message": (
    "You exceeded your current quota, please check your plan and billing details.\n"
    "* Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, "
    "limit: 20, model: example-model, description: Generate content requests per day limit exceeded on Free Tier.\n"
    "Please retry in 23h9m56.513575011s."), "status": "RESOURCE_EXHAUSTED"}}])
MINUTE = json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Rate limit.",
                               "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}})
OK = {"choices": [{"message": {"role": "assistant", "content": "fine"}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 3, "completion_tokens": 1}}


class Clock(object):
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    async def sleep(self, s):
        self.slept.append(s)
        self.now += s


def model(responses, clock):
    seq = list(responses)

    def handler(request):
        status, body = seq.pop(0)
        return httpx.Response(status, text=body if isinstance(body, str) else json.dumps(body),
                              headers={"content-type": "application/json"})

    env = {"MODEL_NAME": "gemini-x", "MODEL_BASE_URL": "http://m/v1", "VERITAS_STREAM": "0"}
    return llm.Model(env, transport=httpx.MockTransport(handler), sleep=clock.sleep, clock=clock)


class RetryHints(unittest.IsolatedAsyncioTestCase):
    def test_parse(self):
        self.assertAlmostEqual(llm.retry_hint(DAILY), 23 * 3600 + 9 * 60 + 56.513575011, places=3)
        self.assertEqual(llm.retry_hint(MINUTE), 7.0)
        self.assertEqual(llm.retry_hint("Please retry in 45s."), 45.0)
        self.assertEqual(llm.retry_hint("Please retry in 2m5s"), 125.0)
        self.assertEqual(llm.retry_hint("requests per day limit exceeded"), float("inf"))
        self.assertIsNone(llm.retry_hint("model is overloaded"))

    async def test_daily_quota_stops_without_waiting(self):
        clock = Clock()
        m = model([(429, DAILY)], clock)
        with self.assertRaises(llm.OutOfTime):
            await m.complete([{"role": "user", "content": "hi"}], [], deadline=3600)
        self.assertEqual(clock.slept, [])
        await m.close()

    async def test_short_hint_is_honored(self):
        clock = Clock()
        m = model([(429, MINUTE), (200, OK)], clock)
        msg, finish, usage = await m.complete([{"role": "user", "content": "hi"}], [], deadline=3600)
        self.assertEqual(msg["content"], "fine")
        self.assertEqual(clock.slept, [7.0])
        await m.close()

    async def test_plain_overload_uses_backoff(self):
        clock = Clock()
        m = model([(503, "overloaded"), (200, OK)], clock)
        await m.complete([{"role": "user", "content": "hi"}], [], deadline=3600)
        self.assertEqual(clock.slept, [llm.RETRY_WAITS[0]])
        await m.close()


if __name__ == "__main__":
    unittest.main()
