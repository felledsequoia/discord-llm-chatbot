"""What the model is told about the things in a message, and in which order."""

from unittest.mock import MagicMock

from discord import Attachment, Embed, Message

from bot.modality import InputItem, InputModality, collect_input_items
from bot.result_aggregator import IMPLICIT_ACK_THOUGHTS_PROMPT, ResultAggregator


def test_result_aggregator_formatting() -> None:
    """Test that ResultAggregator formats results correctly."""
    aggregator = ResultAggregator()

    # Add some mock results
    mock_item1 = InputItem("attachment", MagicMock(filename="test.jpg"), 0)
    mock_item2 = InputItem("url", "https://example.com/doc.pdf", 1)

    aggregator.add_result(
        0,
        mock_item1,
        InputModality.SINGLE_IMAGE,
        "This is an image of a cat.",
        True,
        1.5,
        1,
    )
    aggregator.add_result(
        1,
        mock_item2,
        InputModality.PDF_DOCUMENT,
        "Document contains technical specs.",
        True,
        2.1,
        2,
    )

    # Generate aggregated prompt
    prompt = aggregator.get_aggregated_prompt("Original message text")

    # Verify formatting
    assert "I processed 2 inputs from your message:" in prompt
    assert "[1/2] ✅ Image: test.jpg (1.5s)" in prompt
    assert "[2/2] ✅ PDF Document: doc.pdf (2.1s, 2 attempts)" in prompt
    assert "This is an image of a cat." in prompt
    assert "Document contains technical specs." in prompt
    assert "### Original Message Text:" in prompt
    assert "Original message text" in prompt


def test_result_aggregator_injects_ack_for_media_only_image() -> None:
    """Media-only SINGLE_IMAGE with no other text sources should inject implicit ack+thoughts prompt."""
    aggregator = ResultAggregator()

    mock_item = InputItem(
        "attachment",
        MagicMock(spec=Attachment, filename="doom.jpg", content_type="image/jpeg"),
        0,
    )

    aggregator.add_result(
        0,
        mock_item,
        InputModality.SINGLE_IMAGE,
        "Image 1: A Doomguy screenshot with demons in the background.",
        True,
        1.2,
        1,
    )

    prompt = aggregator.get_aggregated_prompt("")

    assert IMPLICIT_ACK_THOUGHTS_PROMPT in prompt
    assert "doom.jpg" in prompt
    assert "Doomguy" in prompt


def test_result_aggregator_uses_scraped_general_url_text_as_text_source() -> None:
    """Scraped GENERAL_URL text (e.g., tweet caption + VL analysis) should prevent media-only ack injection."""
    aggregator = ResultAggregator()

    mock_item = InputItem(
        "url",
        "https://twitter.com/user/status/123",
        0,
    )

    tweet_vl_block = """VISUAL_FACTS:
tweet caption:
This is a Doom tweet with an image of Doomguy.

vl prompt output:
[image 1/1]
Doomguy stands in front of a horde of demons in a fiery arena."""

    aggregator.add_result(
        0,
        mock_item,
        InputModality.GENERAL_URL,
        tweet_vl_block,
        True,
        2.0,
        1,
    )

    prompt = aggregator.get_aggregated_prompt("")

    # Scraped GENERAL_URL text should count as a text source and disable implicit media-only ack.
    assert IMPLICIT_ACK_THOUGHTS_PROMPT not in prompt
    assert "VISUAL_FACTS:" in prompt
    assert "tweet caption:" in prompt
    assert "This is a Doom tweet with an image of Doomguy." in prompt


def test_collect_input_items_skips_instagram_preview_embed_when_url_present() -> None:
    """Discord link preview embeds for Instagram mirrors should not become duplicate VIDEO_URL items."""
    message = MagicMock(spec=Message)
    message.id = 1502026808160157737
    message.content = "<@12345> https://d.vxinstagram.com/reel/DVMPNJtE50x/?igsh="
    message.attachments = []

    embed = MagicMock(spec=Embed)
    embed.url = "https://d.vxinstagram.com/reel/DVMPNJtE50x/?igsh="
    message.embeds = [embed]

    items = collect_input_items(message)

    assert len(items) == 1
    assert items[0].source_type == "url"
    assert items[0].payload == "https://d.vxinstagram.com/reel/DVMPNJtE50x/?igsh="


def test_collect_input_items_order() -> None:
    """Test that collect_input_items preserves order correctly."""
    message = MagicMock(spec=Message)
    message.content = "Check https://example.com and https://test.org"
    message.attachments = [
        MagicMock(spec=Attachment, filename="file1.pdf"),
        MagicMock(spec=Attachment, filename="file2.jpg"),
    ]
    message.embeds = [MagicMock(spec=Embed)]

    items = collect_input_items(message)

    # Should be: URL1, URL2, attachment1, attachment2, embed1
    assert len(items) == 5
    assert items[0].source_type == "url"
    assert items[0].payload == "https://example.com"
    assert items[1].source_type == "url"
    assert items[1].payload == "https://test.org"
    assert items[2].source_type == "attachment"
    assert items[2].payload.filename == "file1.pdf"
    assert items[3].source_type == "attachment"
    assert items[3].payload.filename == "file2.jpg"
    assert items[4].source_type == "embed"

    # Verify order indices
    for i, item in enumerate(items):
        assert item.order_index == i
