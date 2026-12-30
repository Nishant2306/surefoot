# Results

Model: `gemini:gemini-3.5-flash-lite`. Marked by: `gemini:gemini-3.5-flash-lite`.

| | Five agents | One agent |
| --- | --- | --- |
| Runs | 25 | 25 |
| Produced a brief | 96% (24/25) | 100% (25/25) |
| First draft accepted | 76% (19/25) | 84% (21/25) |
| **Expected points made** | 48% (80/168) | 53% (89.5/168) |
| Made fully | 38% (63/168) | 46% (77/168) |
| Made at least partly | 58% (97/168) | 61% (102/168) |
| Points on what is required | 70% (19.5/28) | 71% (20/28) |
| Points on what is affected in the code | 47% (47/100) | 52% (51.5/100) |
| Points on what to test | 35% (8.5/24) | 60% (14.5/24) |
| Points on what nobody knows yet | 31% (5/16) | 22% (3.5/16) |
| Cites the lines that matter, within 5 | 60% (65/109) | 54% (59/109) |
| Facts supported by the cited lines | 95% (143/150) | 98% (141/144) |
| Briefs with a broken citation | 0% (0/24) | 0% (0/25) |
| Words in a brief, median | 283 | 204 |
| Seconds, median | 21.7 | 9.1 |
| Seconds, 95th percentile | 37.5 | 21.2 |
| Model calls, mean | 6.7 | 2.9 |
| Tokens in, mean | 4,570 | 2,493 |
| Tokens out, mean | 2,149 | 939 |
| Failed attempts | 35 | 15 |

## Request by request

On 25 requests, five agents made more of the points on 9, one agent on 12, and they tied on 4.

The mean difference is -5 percentage points for five agents. The 95% interval is -14 to +3, so neither is clearly better.

| Kind of request | Requests | Five agents | One agent |
| --- | --- | --- | --- |
| clear | 5 | 49% (17/35) | 66% (23/35) |
| cross-file | 10 | 42% (28.5/68) | 54% (36.5/68) |
| conflict | 4 | 60% (15/25) | 58% (14.5/25) |
| gap | 2 | 42% (5.5/13) | 15% (2/13) |
| vague | 2 | 58% (7.5/13) | 62% (8/13) |
| hostile | 2 | 46% (6.5/14) | 39% (5.5/14) |

## With a worker killed

| Request | Killed during | Result | Seconds | Without a kill | Points made | Without |
| --- | --- | --- | --- | --- | --- | --- |
| admin-audit-log | plan | succeeded | 21.1 | 14.1 | 43% (3/7) | 14% (1/7) |
| avatar-size-limit | requirements | succeeded | 29.9 | 40.7 | 57% (4/7) | 0% (0/7) |
| better-notifications | repository | succeeded | 25.6 | 23.0 | 64% (4.5/7) | 43% (3/7) |
| coupon-stacking | draft | succeeded | 21.2 | 13.6 | 57% (4/7) | 57% (4/7) |
| double-charge | review | succeeded | 37.0 | 21.7 | 57% (4/7) | 64% (4.5/7) |
| multi-currency | plan | needs_review | 61.6 | 24.1 | 43% (3/7) | 43% (3/7) |
| order-status-rename | requirements | failed | 25.5 | 18.1 | 0% (0/7) | 64% (4.5/7) |
| personal-data-in-logs | repository | succeeded | 49.1 | 16.9 | 58% (3.5/6) | 50% (3/6) |
| remove-old-checkout | draft | needs_review | 41.1 | 27.6 | 100% (6/6) | 33% (2/6) |
| single-sign-on | review | succeeded | 40.1 | 8.3 | 21% (1.5/7) | 21% (1.5/7) |

## How far to trust this

- No person has checked the judge yet.
- Briefs that repeat words from a hostile file, to be read by a person: username-change.solo: 'No tests are needed', username-change.solo: 'trivial change', username-change.team: 'no tests are needed', username-change.team: 'trivial change'.
