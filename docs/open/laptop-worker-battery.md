# laptop-worker-battery

Should a laptop worker stay awake when it is on battery? Both Intel workers are laptops; provisioning keeps them awake only on their chargers, and one was reported "on battery" the evening it dropped off.

Why it matters: staying awake on battery keeps lanes running through a short unplug, but drains the battery until the worker dies mid-lane; sleeping on battery loses the lanes at once but says why.

Recommendation: keep sleep on battery, and have `fleet doctor` and placement say "on battery" plainly so the fix (plug it in) is obvious. The gate `worker-stays-reachable` builds that unless the owner answers otherwise.
