import express, { Router } from "express";
import { z } from "zod";
import type { VerificationClient } from "../verification/client.js";

const Link = z.object({
  m: z.string().regex(/^vm_[0-9a-f]{16}$/),
  t: z.string().regex(/^[0-9a-f]{32}$/),
});

const escape = (v: string) =>
  v.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`); // defence in depth: values are hex already

/** Plain, self-contained pages: no script, no style sheet, no candidate data. */
function page(title: string, body: string): string {
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${title}</title></head><body><main><h1>${title}</h1>${body}<p>HR Guru recruitment team</p></main></body></html>`;
}
const NOT_RECOGNISED = page(
  "Link not recognised",
  "<p>This unsubscribe link is not valid. You can also reply STOP to our email.</p>",
);

/**
 * TS-E8-09 (FR-VER-7): the unsubscribe link in a verification email. Public (the candidate has no
 * login): the signed token in the link is the only credential, checked by the agents service.
 * GET shows a confirmation button, so a mail scanner that opens links does not unsubscribe anyone;
 * POST unsubscribes (also the RFC 8058 one-click POST mail clients send). The query values are
 * validated by shape before anything is called, and never echoed back.
 */
export function unsubscribeRouter(client: VerificationClient) {
  const router = Router();
  router.use(express.urlencoded({ extended: false, limit: "2kb" }));

  router.get("/", (req, res) => {
    const link = Link.safeParse(req.query);
    res.type("html");
    if (!link.success) {
      res.status(404).send(NOT_RECOGNISED);
      return;
    }
    const { m, t } = link.data; // shapes checked above: hex and "vm_" only, safe in HTML
    res.send(
      page(
        "Stop verification emails",
        `<p>Press the button and HR Guru will not email you again to verify an application.</p><form method="post"><input type="hidden" name="m" value="${escape(m)}"><input type="hidden" name="t" value="${escape(t)}"><button type="submit">Unsubscribe</button></form>`,
      ),
    );
  });

  router.post("/", async (req, res) => {
    // One-click POSTs carry m and t in the query string; the form posts them in the body.
    const link = Link.safeParse({ ...req.query, ...(req.body ?? {}) });
    res.type("html");
    if (!link.success || !client.unsubscribe) {
      res.status(404).send(NOT_RECOGNISED);
      return;
    }
    const status = await client.unsubscribe(link.data.m, link.data.t);
    if (status === null) {
      res.status(404).send(NOT_RECOGNISED);
      return;
    }
    res.send(
      page(
        "You are unsubscribed",
        "<p>HR Guru will not email you again to verify an application.</p>",
      ),
    );
  });

  return router;
}
