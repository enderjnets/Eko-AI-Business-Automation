import { NextRequest, NextResponse } from "next/server";
import { isAllowedOrigin } from "@/lib/origin-check";
import { isSignedIn } from "@/lib/session-check";
import { bufferGraphQL } from "@/lib/buffer-api";
import { clearCache } from "@/lib/api-cache";

export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  if (!isAllowedOrigin(request)) {
    return NextResponse.json(
      { error: "cross-origin request blocked" },
      { status: 403 }
    );
  }
  if (!(await isSignedIn(request))) {
    return NextResponse.json({ error: "Inicia sesión otra vez" }, { status: 401 });
  }
  try {
    const query = `
      mutation {
        deletePost(input: { id: "${(await params).id}" }) {
          __typename
        }
      }
    `;

    const data = await bufferGraphQL(query);
    clearCache("buffer:snapshot:");
    return NextResponse.json({ result: data.deletePost });
  } catch (err: any) {
    return NextResponse.json(
      { error: err.message || "Failed to delete post" },
      { status: 500 }
    );
  }
}
