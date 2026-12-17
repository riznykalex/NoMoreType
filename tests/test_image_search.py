from __future__ import annotations

import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from image_search import (
    LetterBase,
    LetterBaseInfo,
    license_tag,
    normalize_query_crop,
    rank_matches,
    similarity_percent,
)
from letter_database import (
    UKRAINIAN_LOWERCASE,
    UKRAINIAN_UPPERCASE,
    extract_features,
)


def make_vertical_pattern() -> Image.Image:
    image = Image.new("L", (100, 100), 255)
    ImageDraw.Draw(image).rectangle((42, 12, 57, 87), fill=0)
    return image


class ImageSearchTests(unittest.TestCase):
    def test_ukrainian_alphabet_grid_constants(self) -> None:
        self.assertEqual(len(UKRAINIAN_UPPERCASE), 33)
        self.assertEqual(len(UKRAINIAN_LOWERCASE), 33)
        self.assertIn("Ж", UKRAINIAN_UPPERCASE)
        self.assertIn("ж", UKRAINIAN_LOWERCASE)
        self.assertIn("Ґ", UKRAINIAN_UPPERCASE)
        self.assertIn("І", UKRAINIAN_UPPERCASE)
        self.assertIn("Ї", UKRAINIAN_UPPERCASE)

    def test_similarity_percent_conversion(self) -> None:
        self.assertEqual(similarity_percent(0.05), "95%")
        self.assertEqual(similarity_percent(0.047), "95.3%")

    def test_license_tag_only_uses_short_known_label(self) -> None:
        self.assertEqual(license_tag("SIL Open Font License"), "OFL")
        self.assertEqual(license_tag(""), "невідома")

    def test_normalization_handles_dark_or_light_background(self) -> None:
        light_background = make_vertical_pattern()
        dark_background = Image.eval(light_background, lambda value: 255 - value)
        full_selection = Image.new("L", light_background.size, 255)

        light_pattern, light_aspect = normalize_query_crop(light_background)
        dark_pattern, dark_aspect = normalize_query_crop(dark_background)
        masked_light, masked_light_aspect = normalize_query_crop(
            light_background, full_selection
        )
        masked_dark, masked_dark_aspect = normalize_query_crop(
            dark_background, full_selection
        )

        np.testing.assert_array_equal(light_pattern, dark_pattern)
        np.testing.assert_array_equal(masked_light, masked_dark)
        np.testing.assert_array_equal(light_pattern, masked_light)
        self.assertAlmostEqual(light_aspect, dark_aspect)
        self.assertAlmostEqual(masked_light_aspect, masked_dark_aspect)
        self.assertEqual(light_pattern.shape, (64, 64))
        self.assertGreater(np.count_nonzero(light_pattern), 0)

    def test_normalization_ignores_pixels_outside_selection_mask(self) -> None:
        image = Image.new("L", (120, 100), 255)
        ImageDraw.Draw(image).rectangle((51, 15, 66, 84), fill=0)
        selection_mask = Image.new("L", image.size, 0)
        ImageDraw.Draw(selection_mask).polygon(
            [(40, 8), (76, 8), (70, 91), (35, 91)], fill=255
        )
        image_with_neighbor = image.copy()
        ImageDraw.Draw(image_with_neighbor).rectangle((7, 25, 16, 75), fill=0)

        pattern, aspect = normalize_query_crop(image, selection_mask)
        neighbor_pattern, neighbor_aspect = normalize_query_crop(
            image_with_neighbor, selection_mask
        )

        np.testing.assert_array_equal(pattern, neighbor_pattern)
        self.assertAlmostEqual(aspect, neighbor_aspect)

    def test_masked_polarity_uses_background_when_ink_is_majority(self) -> None:
        dark_background = Image.new("L", (120, 100), 0)
        ImageDraw.Draw(dark_background).rectangle((47, 10, 72, 89), fill=255)
        selection_mask = Image.new("L", dark_background.size, 0)
        ImageDraw.Draw(selection_mask).polygon(
            [(40, 5), (80, 5), (80, 95), (40, 95)], fill=255
        )
        light_background = Image.eval(
            dark_background, lambda value: 255 - value
        )

        dark_pattern, dark_aspect = normalize_query_crop(
            dark_background, selection_mask
        )
        light_pattern, light_aspect = normalize_query_crop(
            light_background, selection_mask
        )
        expected_pattern, expected_aspect = normalize_query_crop(dark_background)

        np.testing.assert_array_equal(dark_pattern, light_pattern)
        np.testing.assert_array_equal(dark_pattern, expected_pattern)
        self.assertAlmostEqual(dark_aspect, light_aspect)
        self.assertAlmostEqual(dark_aspect, expected_aspect)

    def test_exact_pattern_ranks_before_a_different_shape(self) -> None:
        query_bitmap, query_aspect = normalize_query_crop(make_vertical_pattern())
        different_image = Image.new("L", (100, 100), 255)
        ImageDraw.Draw(different_image).rectangle((12, 42, 87, 57), fill=0)
        different_bitmap, different_aspect = normalize_query_crop(different_image)

        base = LetterBase(
            info=LetterBaseInfo("Я", Path("."), "ready", 2),
            features=np.stack(
                [
                    extract_features(query_bitmap, query_aspect),
                    extract_features(different_bitmap, different_aspect),
                ]
            ),
            faces=np.array(["exact", "different"]),
            bitmaps=np.stack([query_bitmap, different_bitmap]),
            metadata=[
                {"face_id": "exact", "family": "Exact"},
                {"face_id": "different", "family": "Different"},
            ],
        )

        matches = rank_matches(query_bitmap, query_aspect, base, limit=2)

        self.assertEqual([match.metadata["face_id"] for match in matches], [
            "exact",
            "different",
        ])
        self.assertAlmostEqual(matches[0].distance, 0.0)


if __name__ == "__main__":
    unittest.main()
