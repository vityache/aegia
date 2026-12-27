"""Public YouTube response bodies for the isolated Telegram ingress tests."""

CHANNEL_ID = "UC" + "0" * 22
VIDEO_ID = "abcdefghijk"
CHANNEL_URL = "https://www.youtube.com/@standChannel"


def fetch(url, deadline):
    if url == CHANNEL_URL:
        return '{"channelMetadataRenderer":{"externalId":"' + CHANNEL_ID + '"}}'
    if url == "https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL_ID:
        prefix = "<feed xmlns:yt='http://www.youtube.com/xml/schemas/2015' xmlns:media='http://search.yahoo.com/mrss/'>"
        rows = []
        for video, kind, date, title, views in (
            ("otherVideo1", "watch?v=", "09:55:00", "Обычное видео", "900"),
            (VIDEO_ID, "shorts/", "11:31:00", "Стендовое видео", "482"),
        ):
            rows.append(f"<entry><title>{title}</title><published>2026-01-01T{date}Z</published>"
                        f"<yt:videoId>{video}</yt:videoId><yt:channelId>{CHANNEL_ID}</yt:channelId>"
                        f"<link href='https://www.youtube.com/{kind}{video}'/>"
                        f"<media:group><media:statistics views='{views}'/></media:group></entry>")
        return prefix + "".join(rows) + "</feed>"
    raise AssertionError("Unexpected public YouTube URL in stand")
