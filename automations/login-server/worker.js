// The small server behind "Sign in with GitHub" in CMDAI CODE, for Cloudflare Workers.
//
// GitHub gives a login only to someone who knows the secret of the registered
// app. The secret cannot be inside a program that everyone downloads, so it is
// kept here. This server adds it, passes the answer on and stores nothing.
//
// Settings > Variables and Secrets: CLIENT_ID, CLIENT_SECRET (as a secret).

const CALLBACK = /^http:\/\/127\.0\.0\.1:\d{1,5}\/callback$/;
const text = (value) => typeof value === "string" && value.length > 0 && value.length < 500;
const reply = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return reply({ error: "not_found" }, 404);
    const asked = await request.json().catch(() => null);
    const fields = { client_id: env.CLIENT_ID, client_secret: env.CLIENT_SECRET };
    if (text(asked?.code) && text(asked.code_verifier) && CALLBACK.test(asked.redirect_uri)) {
      Object.assign(fields, { code: asked.code, code_verifier: asked.code_verifier, redirect_uri: asked.redirect_uri });
    } else if (text(asked?.refresh_token)) {
      Object.assign(fields, { grant_type: "refresh_token", refresh_token: asked.refresh_token });
    } else {
      return reply({ error: "bad_request" }, 400);
    }
    const answer = await fetch("https://github.com/login/oauth/access_token", {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    }).catch(() => null);
    const data = await answer?.json().catch(() => null);
    return data ? reply(data) : reply({ error: "github_unreachable", error_description: "GitHub did not answer." }, 502);
  },
};
