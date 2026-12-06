"""Buyer-facing text for the synastry (compatibility) form and page, in JA/EN/ES/DE.

Generic form labels (birth date, prefecture, timezone, ...) come from the
existing ``routes.I18N`` table; only synastry-specific text lives here.
"""

from __future__ import annotations

from typing import Any

SUPPORTED_LANGS = ("ja", "en", "es", "de")

UI: dict[str, dict[str, Any]] = {
    "ja": {
        "eyebrow": "RELATIONSHIP CHART",
        "product_label": "ふたりの相性鑑定",
        "form_title": "ふたりの相性鑑定　入力フォーム",
        "lead_standalone": "注文番号と、おふたりの出生情報を入力してください。",
        "lead_addon": "あなたの出生情報は、購入済みの鑑定データをそのまま使います。お相手の情報だけ入力してください。",
        "order_section": "ご注文情報",
        "chart_url_label": "購入済みの鑑定ページのURL",
        "chart_url_hint": "あなたの鑑定ページ（/chart/…）のURLを貼り付けてください。出生情報をそこから引き継ぎます。",
        "person_a_title": "あなた",
        "person_b_title": "お相手",
        "self_from_chart": "購入済みの鑑定データから引き継ぎます（ここでは変更できません）。",
        "name_label": "名前またはニックネーム",
        "name_placeholder": "例：ひかる",
        "time_label": "出生時刻",
        "time_unknown": "分からない",
        "time_approx": "だいたい分かる",
        "time_exact": "分かる",
        "time_band_label": "生まれた時間帯",
        "partner_time_note": "お相手の出生時刻が分からなくても相性鑑定は可能です。一部の鑑定項目は、判明している出生情報の範囲で読み解きます。",
        "place_label": "出生地",
        "place_domestic": "日本国内",
        "place_overseas": "海外",
        "place_unknown": "分からない（国・地域だけ選ぶ）",
        "place_unknown_tz": "生まれた国・地域（タイムゾーン）",
        "place_unknown_note": "出生地が分からない場合、ハウスとASC・MCは計算しません。惑星の位置は選んだ国・地域の時刻で計算します。",
        "map_hint": "地図をクリックすると緯度・経度が入ります（手入力もできます）。",
        "privacy_note": "お相手の出生情報は、この相性鑑定の計算と表示にのみ使います。データは有効期限（発行から365日）を過ぎると削除されます。お名前はニックネームでもかまいません。",
        "final_agree": "発行後は、出生情報やお相手を変更できないことを確認しました",
        "submit": "入力内容を確認する",
        "confirm_title": "入力内容の確認",
        "confirm_notice": "相性鑑定は、登録したおふたり専用の鑑定データです。発行後は出生情報やお相手を変更することができません。入力内容をご確認ください。",
        "confirm_create": "この内容で相性鑑定を作成する",
        "error_agree": "「発行後は変更できないこと」の確認にチェックを入れてください。",
        "error_time": "{who}の出生時刻を入力してください（分からない場合は「分からない」を選んでください）。",
        "error_band": "{who}の生まれた時間帯を選んでください。",
        "error_timezone": "{who}の生まれた国・地域（タイムゾーン）を選んでください。",
        "error_name": "名前は40文字以内で入力してください。",
        "error_base_chart": "購入済みの鑑定ページを確認できませんでした。URLをご確認ください（有効期限が切れたページや相性鑑定のページは使えません）。",
        "error_calc": "相性データの計算に失敗しました。入力内容をご確認のうえ、もう一度お試しください。",
        "page_title": "{a} と {b} の相性鑑定",
        "default_a": "あなた",
        "default_b": "お相手",
        "birth_date": "生年月日",
        "birth_time": "出生時刻",
        "birth_place": "出生地",
        "unknown": "不明",
        "band_morning": "午前ごろ",
        "band_afternoon": "午後ごろ",
        "band_night": "夜ごろ",
        "place_tz_only": "不明（{tz}）",
        "uncertainty_title": "出生時刻・出生地について",
        "note_time_unknown": "{name}の出生時刻が分からないため、ハウス・ASC・MCは計算していません。",
        "note_time_approx": "{name}の出生時刻が推定のため、ハウス・ASC・MCは計算していません。",
        "note_place_unknown": "{name}の出生地が分からないため、ハウス・ASC・MCは計算していません。",
        "note_signs": "{name}の{bodies}は、生まれた時刻によって星座が変わるため、候補として扱います。",
        "note_ranges": "時刻によって成立したりしなかったりする配置は「可能性」として区別しています。",
        "fixed_note": "この相性鑑定は、登録したおふたり専用です。出生情報やお相手は変更できません。",
        "page_expiry": "このページはURLを知っている人が開けます。有効期限は{expires_label}（発行から365日間）です。",
        "companion_title": "RELATIONSHIP COMPANION",
        "companion_lead": "ふたりの相性データとAIへの指示文を、1つにまとめてAIに渡せます。2人分のデータを別々に添付する必要はありません。",
        "relationship_label": "ふたりの関係",
        "relationship_hint": "あとからいつでも変更できます。選んだ内容はこの端末に保存されます。",
        "relationship_none": "選ばない",
        "theme_label": "相談したいこと（任意）",
        "theme_placeholder": "例：最近すれ違いが多いので、話し合い方のヒントがほしい",
        "theme_hint": "入力した内容はこの端末の中だけで使い、サーバーには送信しません。",
        "reading_mode": "相性鑑定モード",
        "consultation_mode": "相性相談モード",
        "reading_mode_desc": "ふたりの出生データと相性データをもとに、基本的な相性や関係性をまとめて鑑定します。",
        "consultation_mode_desc": "ふたりの相性を理解したAIに、恋愛や人間関係について自由に相談できます。",
        "selected_mode": "選択中：",
        "chart_title": "シナストリーチャート",
        "chart_lead": "内側があなた、外側がお相手です。中央の線はふたりの間のアスペクトです。",
        "chart_loading": "チャートを読み込んでいます…",
        "data_title": "相性鑑定用の詳細データ（YAML）",
        "data_lead": "AIに渡すデータそのものです。上の「AIに送る」には、このデータが含まれています。",
        "copy_yaml": "YAMLだけをコピー",
        "download_yaml": "YAMLを保存",
        "yaml_copied": "YAMLをコピーしました。",
        "notes_title": "ご利用上の注意",
        "notes": [
            "相性鑑定は、ふたりの関係の傾向を読み解くためのものです。相手の気持ちや将来の出来事を確定するものではありません。",
            "出生時刻が分からない場合、一部の項目は可能性として扱います。",
            "このページのURLを他の人に知られると、ふたりの出生情報を見られてしまいます。URLの扱いにご注意ください。",
            "AIの回答は占いとしての解釈です。健康・お金・法律・身の安全に関わることは、専門家にご相談ください。",
        ],
    },
    "en": {
        "eyebrow": "RELATIONSHIP CHART",
        "product_label": "Compatibility reading for two",
        "form_title": "Compatibility reading: input form",
        "lead_standalone": "Enter your order number and both people's birth details.",
        "lead_addon": "Your birth details are taken from the chart you already purchased. Just enter your partner's details.",
        "order_section": "Order details",
        "chart_url_label": "URL of your purchased chart page",
        "chart_url_hint": "Paste the URL of your chart page (/chart/...). Your birth details are carried over from it.",
        "person_a_title": "You",
        "person_b_title": "Your partner",
        "self_from_chart": "Carried over from your purchased chart (cannot be changed here).",
        "name_label": "Name or nickname",
        "name_placeholder": "e.g. Alex",
        "time_label": "Birth time",
        "time_unknown": "I don't know",
        "time_approx": "Roughly",
        "time_exact": "I know it",
        "time_band_label": "Time of day",
        "partner_time_note": "A compatibility reading is possible even if you don't know your partner's birth time. Some items are read only as far as the known birth details allow.",
        "place_label": "Birthplace",
        "place_domestic": "Japan",
        "place_overseas": "Outside Japan",
        "place_unknown": "I don't know (choose a country/region only)",
        "place_unknown_tz": "Country/region of birth (time zone)",
        "place_unknown_note": "If the birthplace is unknown, houses and ASC/MC are not calculated. Planet positions use the time of the chosen country/region.",
        "map_hint": "Click the map to fill in latitude and longitude (you can also type them).",
        "privacy_note": "Your partner's birth details are used only to calculate and show this compatibility reading. The data is deleted after it expires (365 days after issue). A nickname is fine.",
        "final_agree": "I understand that the birth details and the partner cannot be changed after issue",
        "submit": "Review my entries",
        "confirm_title": "Review your entries",
        "confirm_notice": "This compatibility reading is data for the two people registered here only. After it is issued, the birth details and the partner cannot be changed. Please check your entries.",
        "confirm_create": "Create the compatibility reading",
        "error_agree": "Please tick the box to confirm that the details cannot be changed after issue.",
        "error_time": "Please enter the birth time for {who} (choose \"I don't know\" if unknown).",
        "error_band": "Please choose the time of day for {who}.",
        "error_timezone": "Please choose the country/region of birth (time zone) for {who}.",
        "error_name": "Please keep the name within 40 characters.",
        "error_base_chart": "We could not confirm your purchased chart page. Please check the URL (expired pages and compatibility pages cannot be used).",
        "error_calc": "The compatibility data could not be calculated. Please check your entries and try again.",
        "page_title": "{a} & {b}: compatibility reading",
        "default_a": "You",
        "default_b": "Partner",
        "birth_date": "Date of birth",
        "birth_time": "Birth time",
        "birth_place": "Birthplace",
        "unknown": "Unknown",
        "band_morning": "Morning",
        "band_afternoon": "Afternoon",
        "band_night": "Evening",
        "place_tz_only": "Unknown ({tz})",
        "uncertainty_title": "About birth times and places",
        "note_time_unknown": "{name}'s birth time is unknown, so houses, ASC and MC were not calculated.",
        "note_time_approx": "{name}'s birth time is approximate, so houses, ASC and MC were not calculated.",
        "note_place_unknown": "{name}'s birthplace is unknown, so houses, ASC and MC were not calculated.",
        "note_signs": "For {name}, the sign of {bodies} depends on the birth time, so it is treated as a set of candidates.",
        "note_ranges": "Placements that hold only for some birth times are marked as possibilities.",
        "fixed_note": "This compatibility reading belongs to the two people registered. The birth details and the partner cannot be changed.",
        "page_expiry": "Anyone with this URL can open the page. It expires on {expires_label} (365 days after issue).",
        "companion_title": "RELATIONSHIP COMPANION",
        "companion_lead": "Send the compatibility data and the instructions for the AI together in one go. There is no need to attach two people's data separately.",
        "relationship_label": "Your relationship",
        "relationship_hint": "You can change this at any time. Your choice is saved on this device.",
        "relationship_none": "Not selected",
        "theme_label": "What you'd like to ask (optional)",
        "theme_placeholder": "e.g. We keep misunderstanding each other. How can we talk things through?",
        "theme_hint": "What you type is used only on this device and is not sent to our server.",
        "reading_mode": "Compatibility reading",
        "consultation_mode": "Relationship consultation",
        "reading_mode_desc": "A complete reading of your basic compatibility and relationship, based on both birth charts and the synastry data.",
        "consultation_mode_desc": "Talk freely about love and relationships with an AI that understands your compatibility.",
        "selected_mode": "Selected: ",
        "chart_title": "Synastry chart",
        "chart_lead": "The inner ring is you and the outer ring is your partner. Lines in the centre are aspects between you.",
        "chart_loading": "Loading the chart...",
        "data_title": "Detailed compatibility data (YAML)",
        "data_lead": "This is the data given to the AI. \"Send to AI\" above already includes it.",
        "copy_yaml": "Copy YAML only",
        "download_yaml": "Save YAML",
        "yaml_copied": "YAML copied.",
        "notes_title": "Notes",
        "notes": [
            "A compatibility reading describes tendencies in a relationship. It does not decide anyone's feelings or future events.",
            "If a birth time is unknown, some items are treated as possibilities.",
            "Anyone who learns this page's URL can see both people's birth details. Please keep the URL private.",
            "AI answers are astrological interpretations. For health, money, legal or safety matters, consult a professional.",
        ],
    },
    "es": {
        "eyebrow": "RELATIONSHIP CHART",
        "product_label": "Lectura de compatibilidad para dos",
        "form_title": "Lectura de compatibilidad: formulario",
        "lead_standalone": "Introduce tu número de pedido y los datos de nacimiento de ambas personas.",
        "lead_addon": "Tus datos de nacimiento se toman de la carta que ya compraste. Solo introduce los datos de la otra persona.",
        "order_section": "Datos del pedido",
        "chart_url_label": "URL de tu página de carta comprada",
        "chart_url_hint": "Pega la URL de tu página de carta (/chart/...). Tus datos de nacimiento se toman de ella.",
        "person_a_title": "Tú",
        "person_b_title": "La otra persona",
        "self_from_chart": "Tomado de tu carta comprada (no se puede cambiar aquí).",
        "name_label": "Nombre o apodo",
        "name_placeholder": "p. ej., Alex",
        "time_label": "Hora de nacimiento",
        "time_unknown": "No la sé",
        "time_approx": "Aproximadamente",
        "time_exact": "La sé",
        "time_band_label": "Momento del día",
        "partner_time_note": "La lectura de compatibilidad es posible aunque no sepas la hora de nacimiento de la otra persona. Algunos puntos se interpretan solo hasta donde lo permiten los datos conocidos.",
        "place_label": "Lugar de nacimiento",
        "place_domestic": "Japón",
        "place_overseas": "Fuera de Japón",
        "place_unknown": "No lo sé (elegir solo país/región)",
        "place_unknown_tz": "País/región de nacimiento (zona horaria)",
        "place_unknown_note": "Si se desconoce el lugar de nacimiento, no se calculan las casas ni el ASC/MC. Los planetas se calculan con la hora del país/región elegido.",
        "map_hint": "Haz clic en el mapa para rellenar la latitud y la longitud (también puedes escribirlas).",
        "privacy_note": "Los datos de nacimiento de la otra persona solo se usan para calcular y mostrar esta lectura. Se eliminan al caducar (365 días después de la emisión). Puedes usar un apodo.",
        "final_agree": "Entiendo que tras la emisión no se pueden cambiar los datos de nacimiento ni la otra persona",
        "submit": "Revisar los datos",
        "confirm_title": "Revisa tus datos",
        "confirm_notice": "Esta lectura de compatibilidad es solo para las dos personas registradas. Tras la emisión no se pueden cambiar los datos de nacimiento ni la otra persona. Revisa los datos introducidos.",
        "confirm_create": "Crear la lectura de compatibilidad",
        "error_agree": "Marca la casilla para confirmar que los datos no se pueden cambiar tras la emisión.",
        "error_time": "Introduce la hora de nacimiento de {who} (elige «No la sé» si no la conoces).",
        "error_band": "Elige el momento del día de {who}.",
        "error_timezone": "Elige el país/región de nacimiento de {who} (zona horaria).",
        "error_name": "El nombre debe tener como máximo 40 caracteres.",
        "error_base_chart": "No pudimos confirmar tu página de carta comprada. Revisa la URL (no se pueden usar páginas caducadas ni de compatibilidad).",
        "error_calc": "No se pudieron calcular los datos de compatibilidad. Revisa los datos e inténtalo de nuevo.",
        "page_title": "{a} y {b}: lectura de compatibilidad",
        "default_a": "Tú",
        "default_b": "La otra persona",
        "birth_date": "Fecha de nacimiento",
        "birth_time": "Hora de nacimiento",
        "birth_place": "Lugar de nacimiento",
        "unknown": "Desconocido",
        "band_morning": "Mañana",
        "band_afternoon": "Tarde",
        "band_night": "Noche",
        "place_tz_only": "Desconocido ({tz})",
        "uncertainty_title": "Sobre horas y lugares de nacimiento",
        "note_time_unknown": "Se desconoce la hora de nacimiento de {name}, así que no se calcularon las casas ni el ASC/MC.",
        "note_time_approx": "La hora de nacimiento de {name} es aproximada, así que no se calcularon las casas ni el ASC/MC.",
        "note_place_unknown": "Se desconoce el lugar de nacimiento de {name}, así que no se calcularon las casas ni el ASC/MC.",
        "note_signs": "En {name}, el signo de {bodies} depende de la hora de nacimiento, así que se trata como candidatos.",
        "note_ranges": "Las configuraciones que solo se cumplen para algunas horas se marcan como posibilidades.",
        "fixed_note": "Esta lectura de compatibilidad pertenece a las dos personas registradas. No se pueden cambiar los datos de nacimiento ni la otra persona.",
        "page_expiry": "Cualquiera con esta URL puede abrir la página. Caduca el {expires_label} (365 días después de la emisión).",
        "companion_title": "RELATIONSHIP COMPANION",
        "companion_lead": "Envía a la IA los datos de compatibilidad y las instrucciones juntos, de una vez. No hace falta adjuntar por separado los datos de dos personas.",
        "relationship_label": "Vuestra relación",
        "relationship_hint": "Puedes cambiarlo cuando quieras. Tu elección se guarda en este dispositivo.",
        "relationship_none": "Sin elegir",
        "theme_label": "Lo que quieres consultar (opcional)",
        "theme_placeholder": "p. ej., últimamente no nos entendemos; ¿cómo podemos hablarlo?",
        "theme_hint": "Lo que escribas solo se usa en este dispositivo y no se envía a nuestro servidor.",
        "reading_mode": "Lectura de compatibilidad",
        "consultation_mode": "Consulta sobre la relación",
        "reading_mode_desc": "Una lectura completa de vuestra compatibilidad básica y de la relación, basada en ambas cartas y los datos de sinastría.",
        "consultation_mode_desc": "Habla libremente sobre amor y relaciones con una IA que entiende vuestra compatibilidad.",
        "selected_mode": "Seleccionado: ",
        "chart_title": "Carta de sinastría",
        "chart_lead": "El anillo interior eres tú y el exterior, la otra persona. Las líneas del centro son los aspectos entre ambos.",
        "chart_loading": "Cargando la carta...",
        "data_title": "Datos detallados de compatibilidad (YAML)",
        "data_lead": "Son los datos que recibe la IA. \"Enviar a la IA\" ya los incluye.",
        "copy_yaml": "Copiar solo el YAML",
        "download_yaml": "Guardar YAML",
        "yaml_copied": "YAML copiado.",
        "notes_title": "Notas",
        "notes": [
            "La lectura de compatibilidad describe tendencias de una relación. No decide los sentimientos de nadie ni hechos futuros.",
            "Si se desconoce una hora de nacimiento, algunos puntos se tratan como posibilidades.",
            "Quien conozca la URL de esta página puede ver los datos de nacimiento de ambos. Mantén la URL en privado.",
            "Las respuestas de la IA son interpretaciones astrológicas. Para salud, dinero, temas legales o seguridad, consulta a un profesional.",
        ],
    },
    "de": {
        "eyebrow": "RELATIONSHIP CHART",
        "product_label": "Partnerschaftshoroskop für zwei",
        "form_title": "Partnerschaftshoroskop: Eingabeformular",
        "lead_standalone": "Gib deine Bestellnummer und die Geburtsdaten beider Personen ein.",
        "lead_addon": "Deine Geburtsdaten werden aus deinem bereits gekauften Horoskop übernommen. Gib nur die Daten deines Gegenübers ein.",
        "order_section": "Bestelldaten",
        "chart_url_label": "URL deiner gekauften Horoskopseite",
        "chart_url_hint": "Füge die URL deiner Horoskopseite (/chart/...) ein. Deine Geburtsdaten werden daraus übernommen.",
        "person_a_title": "Du",
        "person_b_title": "Dein Gegenüber",
        "self_from_chart": "Aus deinem gekauften Horoskop übernommen (hier nicht änderbar).",
        "name_label": "Name oder Spitzname",
        "name_placeholder": "z. B. Alex",
        "time_label": "Geburtszeit",
        "time_unknown": "Weiß ich nicht",
        "time_approx": "Ungefähr",
        "time_exact": "Weiß ich",
        "time_band_label": "Tageszeit",
        "partner_time_note": "Ein Partnerschaftshoroskop ist auch ohne die Geburtszeit deines Gegenübers möglich. Einige Punkte werden nur so weit gedeutet, wie es die bekannten Geburtsdaten erlauben.",
        "place_label": "Geburtsort",
        "place_domestic": "Japan",
        "place_overseas": "Außerhalb Japans",
        "place_unknown": "Weiß ich nicht (nur Land/Region wählen)",
        "place_unknown_tz": "Geburtsland/-region (Zeitzone)",
        "place_unknown_note": "Ist der Geburtsort unbekannt, werden Häuser und ASC/MC nicht berechnet. Die Planeten werden mit der Uhrzeit des gewählten Landes berechnet.",
        "map_hint": "Klicke auf die Karte, um Breiten- und Längengrad einzutragen (oder tippe sie ein).",
        "privacy_note": "Die Geburtsdaten deines Gegenübers werden nur für die Berechnung und Anzeige dieses Horoskops verwendet. Sie werden nach Ablauf (365 Tage nach Ausstellung) gelöscht. Ein Spitzname genügt.",
        "final_agree": "Mir ist klar, dass Geburtsdaten und Gegenüber nach der Ausstellung nicht mehr geändert werden können",
        "submit": "Eingaben prüfen",
        "confirm_title": "Eingaben prüfen",
        "confirm_notice": "Dieses Partnerschaftshoroskop gilt nur für die beiden hier eingetragenen Personen. Nach der Ausstellung können Geburtsdaten und Gegenüber nicht mehr geändert werden. Bitte prüfe deine Eingaben.",
        "confirm_create": "Partnerschaftshoroskop erstellen",
        "error_agree": "Bitte bestätige mit dem Häkchen, dass die Angaben nach der Ausstellung nicht geändert werden können.",
        "error_time": "Bitte gib die Geburtszeit für {who} ein (wähle „Weiß ich nicht“, falls unbekannt).",
        "error_band": "Bitte wähle die Tageszeit für {who}.",
        "error_timezone": "Bitte wähle das Geburtsland/die Region für {who} (Zeitzone).",
        "error_name": "Der Name darf höchstens 40 Zeichen lang sein.",
        "error_base_chart": "Deine gekaufte Horoskopseite konnte nicht bestätigt werden. Bitte prüfe die URL (abgelaufene Seiten und Partnerschaftsseiten sind nicht möglich).",
        "error_calc": "Die Kompatibilitätsdaten konnten nicht berechnet werden. Bitte prüfe deine Eingaben und versuche es erneut.",
        "page_title": "{a} & {b}: Partnerschaftshoroskop",
        "default_a": "Du",
        "default_b": "Gegenüber",
        "birth_date": "Geburtsdatum",
        "birth_time": "Geburtszeit",
        "birth_place": "Geburtsort",
        "unknown": "Unbekannt",
        "band_morning": "Vormittag",
        "band_afternoon": "Nachmittag",
        "band_night": "Abend",
        "place_tz_only": "Unbekannt ({tz})",
        "uncertainty_title": "Zu Geburtszeiten und -orten",
        "note_time_unknown": "Die Geburtszeit von {name} ist unbekannt, daher wurden Häuser, ASC und MC nicht berechnet.",
        "note_time_approx": "Die Geburtszeit von {name} ist nur ungefähr bekannt, daher wurden Häuser, ASC und MC nicht berechnet.",
        "note_place_unknown": "Der Geburtsort von {name} ist unbekannt, daher wurden Häuser, ASC und MC nicht berechnet.",
        "note_signs": "Bei {name} hängt das Zeichen von {bodies} von der Geburtszeit ab und wird daher als Kandidaten behandelt.",
        "note_ranges": "Konstellationen, die nur für einige Geburtszeiten gelten, sind als Möglichkeiten gekennzeichnet.",
        "fixed_note": "Dieses Partnerschaftshoroskop gehört den beiden eingetragenen Personen. Geburtsdaten und Gegenüber können nicht geändert werden.",
        "page_expiry": "Jede Person mit dieser URL kann die Seite öffnen. Sie läuft am {expires_label} ab (365 Tage nach Ausstellung).",
        "companion_title": "RELATIONSHIP COMPANION",
        "companion_lead": "Sende die Kompatibilitätsdaten und die Anweisungen für die KI in einem Schritt. Die Daten zweier Personen müssen nicht getrennt angehängt werden.",
        "relationship_label": "Eure Beziehung",
        "relationship_hint": "Du kannst das jederzeit ändern. Deine Auswahl wird auf diesem Gerät gespeichert.",
        "relationship_none": "Keine Auswahl",
        "theme_label": "Worüber du sprechen möchtest (optional)",
        "theme_placeholder": "z. B. Wir missverstehen uns oft. Wie können wir besser darüber reden?",
        "theme_hint": "Deine Eingabe wird nur auf diesem Gerät verwendet und nicht an unseren Server gesendet.",
        "reading_mode": "Kompatibilitätsdeutung",
        "consultation_mode": "Beziehungsberatung",
        "reading_mode_desc": "Eine vollständige Deutung eurer grundlegenden Kompatibilität und Beziehung, auf Basis beider Horoskope und der Synastrie-Daten.",
        "consultation_mode_desc": "Sprich frei über Liebe und Beziehungen mit einer KI, die eure Kompatibilität kennt.",
        "selected_mode": "Ausgewählt: ",
        "chart_title": "Synastrie-Horoskop",
        "chart_lead": "Der innere Ring bist du, der äußere dein Gegenüber. Die Linien in der Mitte sind Aspekte zwischen euch.",
        "chart_loading": "Horoskop wird geladen...",
        "data_title": "Detaillierte Kompatibilitätsdaten (YAML)",
        "data_lead": "Das sind die Daten, die die KI erhält. \"An KI senden\" enthält sie bereits.",
        "copy_yaml": "Nur YAML kopieren",
        "download_yaml": "YAML speichern",
        "yaml_copied": "YAML kopiert.",
        "notes_title": "Hinweise",
        "notes": [
            "Ein Partnerschaftshoroskop beschreibt Tendenzen einer Beziehung. Es legt weder Gefühle noch künftige Ereignisse fest.",
            "Ist eine Geburtszeit unbekannt, werden manche Punkte als Möglichkeiten behandelt.",
            "Wer die URL dieser Seite kennt, kann die Geburtsdaten beider Personen sehen. Bitte halte die URL privat.",
            "KI-Antworten sind astrologische Deutungen. Bei Gesundheit, Geld, Recht oder Sicherheit wende dich an Fachleute.",
        ],
    },
}

BODY_LABELS = {
    "ja": {"Sun": "太陽", "Moon": "月", "Mercury": "水星", "Venus": "金星", "Mars": "火星",
           "Jupiter": "木星", "Saturn": "土星", "Uranus": "天王星", "Neptune": "海王星", "Pluto": "冥王星"},
    "en": {}, "es": {"Sun": "Sol", "Moon": "Luna", "Mercury": "Mercurio", "Venus": "Venus", "Mars": "Marte"},
    "de": {"Sun": "Sonne", "Moon": "Mond", "Mercury": "Merkur", "Venus": "Venus", "Mars": "Mars"},
}
SIGN_LABELS = {
    "ja": {"Ari": "牡羊座", "Tau": "牡牛座", "Gem": "双子座", "Can": "蟹座", "Leo": "獅子座", "Vir": "乙女座",
           "Lib": "天秤座", "Sco": "蠍座", "Sag": "射手座", "Cap": "山羊座", "Aqu": "水瓶座", "Pis": "魚座"},
    "en": {"Ari": "Aries", "Tau": "Taurus", "Gem": "Gemini", "Can": "Cancer", "Leo": "Leo", "Vir": "Virgo",
           "Lib": "Libra", "Sco": "Scorpio", "Sag": "Sagittarius", "Cap": "Capricorn", "Aqu": "Aquarius", "Pis": "Pisces"},
    "es": {"Ari": "Aries", "Tau": "Tauro", "Gem": "Géminis", "Can": "Cáncer", "Leo": "Leo", "Vir": "Virgo",
           "Lib": "Libra", "Sco": "Escorpio", "Sag": "Sagitario", "Cap": "Capricornio", "Aqu": "Acuario", "Pis": "Piscis"},
    "de": {"Ari": "Widder", "Tau": "Stier", "Gem": "Zwillinge", "Can": "Krebs", "Leo": "Löwe", "Vir": "Jungfrau",
           "Lib": "Waage", "Sco": "Skorpion", "Sag": "Schütze", "Cap": "Steinbock", "Aqu": "Wassermann", "Pis": "Fische"},
}


def ui(lang: str) -> dict[str, Any]:
    return UI[lang if lang in UI else "en"]


def _lang(lang: str) -> str:
    return lang if lang in UI else "en"


def person_display_name(person: dict[str, Any], role: str, lang: str) -> str:
    name = str(person.get("display_name") or "").strip()
    if name:
        return f"{name}さん" if _lang(lang) == "ja" and not name.endswith("さん") else name
    return ui(lang)["default_a" if role == "a" else "default_b"]


def person_badges(person: dict[str, Any], lang: str, tz_labels: dict[str, str] | None = None) -> dict[str, str]:
    text = ui(lang)
    birth_time = person.get("birth_time") or {}
    status = birth_time.get("status")
    if status == "exact":
        time_label = str(birth_time.get("value") or "")
    elif status == "approximate":
        time_label = text.get(f"band_{birth_time.get('range_label')}", text["unknown"])
    else:
        time_label = text["unknown"]
    place = person.get("birth_place") or {}
    if place.get("status") == "known":
        place_label = str(place.get("label") or "")
    else:
        tz_name = str(place.get("timezone") or "")
        place_label = text["place_tz_only"].format(tz=(tz_labels or {}).get(tz_name, tz_name))
    return {
        "birth_date": str(person.get("birth_date") or ""),
        "birth_time": time_label,
        "time_known": status == "exact",
        "birth_place": place_label,
        "place_known": place.get("status") == "known",
    }


def uncertainty_notes(doc: dict[str, Any], lang: str) -> list[str]:
    """Plain-language list of what is uncertain or not calculated, per person."""
    text = ui(lang)
    lang = _lang(lang)
    notes: list[str] = []
    ranged = False
    for role in ("a", "b"):
        person = (doc.get("persons") or {}).get(role) or {}
        name = person_display_name(person, role, lang)
        status = (person.get("birth_time") or {}).get("status")
        if status == "unknown":
            notes.append(text["note_time_unknown"].format(name=name))
        elif status == "approximate":
            notes.append(text["note_time_approx"].format(name=name))
        elif (person.get("birth_place") or {}).get("status") != "known":
            notes.append(text["note_place_unknown"].format(name=name))
        uncertain = []
        for body_name, body in (person.get("bodies") or {}).items():
            if body.get("status") == "range":
                ranged = True
            if body.get("sign_certain") is False:
                signs = "／".join(SIGN_LABELS[lang].get(c["sign"], c["sign"]) for c in body.get("sign_candidates") or [])
                label = BODY_LABELS[lang].get(body_name, body_name)
                uncertain.append(f"{label}（{signs}）" if lang == "ja" else f"{label} ({signs.replace('／', ' / ')})")
        if uncertain:
            joiner = "・" if lang == "ja" else ", "
            notes.append(text["note_signs"].format(name=name, bodies=joiner.join(uncertain)))
    if ranged:
        notes.append(text["note_ranges"])
    return notes
