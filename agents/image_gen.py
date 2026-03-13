"""Agent 4: Image Generation — Imagen 4.0 Fast, rotating styles, no text."""
import asyncio
import logging
import os
import random
import time
from datetime import datetime

from google import genai
from google.genai import types
from dotenv import load_dotenv

import sys
sys.path.insert(0, "/opt/content-pipeline")
from database import fetch_all, fetch_one, execute

load_dotenv("/opt/content-pipeline/.env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("image_gen")

IMAGE_DIR = "/opt/content-pipeline/images"

IMAGE_STYLES = [
    {
        "name": "editorial_dark",
        "prompt": "Professional editorial graphic. Dark navy background with clean geometric shapes and subtle line patterns. Minimalist. High contrast. Studio quality, 4K HDR."
    },
    {
        "name": "idaho_landscape",
        "prompt": "Dramatic Idaho landscape photography style. Mountain ridgelines, river valleys, or high desert at golden hour. Warm natural tones. Wide angle landscape. No text overlay needed. 4K HDR."
    },
    {
        "name": "blueprint_technical",
        "prompt": "Technical blueprint style graphic on dark blue background. White line drawings, engineering schematic aesthetic. Clean grid lines, precise geometry. Architectural drafting feel. High quality."
    },
    {
        "name": "warm_community",
        "prompt": "Warm, inviting community photography style. Small town main street, courthouse steps, town hall meeting room. Golden warm lighting. Soft focus background. Authentic, not stock. 4K HDR."
    },
    {
        "name": "data_visualization",
        "prompt": "Clean data visualization aesthetic. Abstract chart elements, flowing trend lines, node connections on a light background. Teal, charcoal, and white color palette. Modern infographic feel. High quality."
    },
    {
        "name": "topographic_abstract",
        "prompt": "Abstract topographic map aesthetic. Layered contour lines in earth tones — sage green, sandstone, slate blue. Subtle elevation shading. Cartographic precision. Minimalist. High quality."
    },
    {
        "name": "aerial_grid",
        "prompt": "Aerial photography of rural agricultural grid. Idaho farmland patterns, pivot irrigation circles, patchwork fields. Geometric from above. Rich greens and golds. Drone perspective, 4K HDR."
    },
    {
        "name": "modern_glass",
        "prompt": "Modern architectural photography. Clean glass and steel government building. Reflections, leading lines, strong geometry. Cool blue and silver tones. Professional architectural photo, 4K HDR."
    },
    {
        "name": "paper_texture",
        "prompt": "Textured craft paper collage style. Layered paper cutouts, torn edges, handmade feel. Muted natural colors — kraft brown, sage, cream, dusty blue. Tactile and warm. High quality."
    },
    {
        "name": "sunset_silhouette",
        "prompt": "Dramatic sunset silhouette. Idaho treeline or mountain ridge against vivid orange and purple sky. High contrast. No people. Cinematic wide angle, 4K HDR."
    },
    {
        "name": "clean_flat",
        "prompt": "Modern flat design illustration. Bold solid colors, clean vector shapes, no gradients. Teal, coral, and charcoal palette. Tech-forward but approachable. Crisp edges. High quality."
    },
]

CATEGORY_VISUALS = {
    "procurement": "Abstract visual suggesting contracts, handshakes, or organized documents. Clean iconography.",
    "lessons_learned": "Cautionary but constructive visual — a shield, a guardrail, a checklist with a warning accent. Not negative or scary.",
    "public_policy": "Visual suggesting legislation, capitol buildings, or policy documents. Gravitas without being heavy.",
    "good_news": "Warm, optimistic visual — Idaho landscape, community imagery, upward-trending elements.",
    "leadership": "Visual suggesting direction, governance, steady hands — compass, gavel, meeting table.",
    "idaho_local": "Idaho-specific imagery — state outline, county map silhouette, mountain/river motifs.",
    "ces_relevant": "Cooperative purchasing theme — connected nodes, partnership, value/savings iconography.",
    "how_to": "Instructional feel — numbered steps, checklist, clean process flow.",
}


def select_style(processed_item_id: int) -> dict:
    """Select a style using the item ID as seed so it's deterministic
    but varied. Same item always gets same style if regenerated."""
    random.seed(processed_item_id)
    style = random.choice(IMAGE_STYLES)
    random.seed()  # reset seed for normal operation
    return style


def build_image_prompt(processed_item: dict, content_piece: dict) -> str:
    style = select_style(processed_item["id"])
    categories = processed_item.get("categories", [])
    primary_category = categories[0] if categories else "general"
    category_visual = CATEGORY_VISUALS.get(primary_category, "")

    return (
        f"{style['prompt']}\n\n"
        f"Subject matter: {processed_item.get('summary', '')}\n\n"
        f"Visual direction: {category_visual}\n\n"
        "CRITICAL: Do NOT include any text, words, letters, numbers, or "
        "typography in the image. No headlines, no captions, no watermarks, "
        "no labels. Pure visual only.\n\n"
        "Aspect ratio should be suitable for a LinkedIn post header image. "
        "Professional quality. No clip art, no cartoons."
    )


async def get_pieces_needing_images():
    return await fetch_all(
        """SELECT cp.id, cp.processed_item_id, cp.headline
           FROM content.content_pieces cp
           WHERE cp.content_type = 'linkedin_short'
             AND cp.image_path IS NULL
           ORDER BY cp.id"""
    )


async def get_processed_item(pid: int):
    return await fetch_one(
        "SELECT * FROM content.processed_items WHERE id = :pid",
        {"pid": pid}
    )


async def set_image_path(processed_item_id: int, image_path: str, image_prompt: str):
    await execute(
        """UPDATE content.content_pieces
           SET image_path = :path, image_prompt = :prompt
           WHERE processed_item_id = :pid""",
        {"path": image_path, "prompt": image_prompt, "pid": processed_item_id}
    )


async def run_image_gen():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        log.warning("GEMINI_API_KEY not set, skipping image generation")
        return

    client = genai.Client(api_key=api_key)
    model = os.getenv("GEMINI_IMAGE_MODEL", "imagen-4.0-fast-generate-001")

    pieces = await get_pieces_needing_images()
    log.info(f"Generating images for {len(pieces)} items")

    if not pieces:
        log.info("No images to generate")
        return

    date_dir = f"{IMAGE_DIR}/{datetime.now().strftime('%Y-%m-%d')}"
    os.makedirs(date_dir, exist_ok=True)

    for i, piece in enumerate(pieces):
        processed_item = await get_processed_item(piece["processed_item_id"])
        if not processed_item:
            log.warning(f"No processed item found for piece {piece['id']}")
            continue

        prompt = build_image_prompt(processed_item, piece)

        try:
            response = client.models.generate_images(
                model=model,
                prompt=prompt,
                config=types.GenerateImagesConfig(
                    number_of_images=1,
                    aspect_ratio="16:9",
                ),
            )

            for generated_image in response.generated_images:
                image_path = f"{date_dir}/piece_{piece['processed_item_id']}.png"
                generated_image.image.save(image_path)

                await set_image_path(
                    processed_item_id=piece["processed_item_id"],
                    image_path=image_path,
                    image_prompt=prompt,
                )
                log.info(f"Generated image for item {piece['processed_item_id']} ({i+1}/{len(pieces)})")
                break

            # Rate limit: ~10 requests/minute on paid tier
            if i < len(pieces) - 1:
                time.sleep(3)

        except Exception as e:
            log.error(f"Image gen failed for item {piece['processed_item_id']}: {e}")
            continue

    log.info("Image generation complete")


if __name__ == "__main__":
    asyncio.run(run_image_gen())
