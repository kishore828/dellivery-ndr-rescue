"""Multilingual reply templates (en / hinglish / hi / ta).

The agent speaks the customer's language, switches when the customer switches,
and never promises refunds, discounts or free delivery.
"""
from __future__ import annotations

LANGUAGES = ("en", "hinglish", "hi", "ta")

T = {
    "opening": {
        "CUSTOMER_NOT_REACHABLE": {
            "en": "Hello! This is {brand} delivery support. We tried to deliver your "
                  "order (AWB …{awb4}) today but you weren't available. When should we "
                  "try again? You can pick any day from today up to 3 days ahead "
                  "(except Sunday) with a morning, afternoon or evening slot.",
            "hinglish": "Namaste! {brand} delivery support se bol rahe hain. Aapka order "
                        "(AWB …{awb4}) aaj deliver nahi ho paya kyunki aap ghar pe nahi "
                        "the. Hum kab dobara aaye? Aaj se 3 din ke andar (Sunday chhod "
                        "kar) subah, dopahar ya shaam ka time bataiye.",
            "hi": "नमस्ते! {brand} डिलीवरी सपोर्ट से बात कर रहे हैं। आपका ऑर्डर "
                  "(AWB …{awb4}) आज नहीं दे पाए क्योंकि आप घर पर नहीं थे। हम कब दोबारा "
                  "आएँ? आज से 3 दिन के अंदर (रविवार छोड़कर) सुबह, दोपहर या शाम का समय "
                  "बताइए।",
            "ta": "வணக்கம்! {brand} டெலிவரி ஆதரவு பேசுகிறது. உங்கள் ஆர்டர் "
                  "(AWB …{awb4}) இன்று வழங்க முடியவில்லை — நீங்கள் இருக்கவில்லை. "
                  "எப்போது மீண்டும் முயற்சிக்க வேண்டும்? இன்று முதல் 3 நாட்களுக்குள் "
                  "(ஞாயிறு தவிர) காலை, மதியம் அல்லது மாலை நேரம் சொல்லுங்கள்.",
        },
        "FUTURE_DELIVERY_REQUESTED": {
            "en": "Hello! This is {brand} delivery support. You had asked us to come "
                  "later for order AWB …{awb4}. When should we deliver? Any day from "
                  "today up to 3 days ahead (no Sundays), morning, afternoon or "
                  "evening.",
            "hinglish": "Namaste! {brand} delivery support se baat kar rahe hain. Aapne "
                        "kaha tha ki baad me deliver karein (AWB …{awb4}). Hum kab "
                        "aaye? Aaj se 3 din ke andar (Sunday chhod kar) subah, dopahar "
                        "ya shaam.",
            "hi": "नमस्ते! {brand} डिलीवरी सपोर्ट से बात हो रही है। आपने कहा था कि बाद "
                  "में डिलीवर करें (AWB …{awb4})। हम कब आएँ? आज से 3 दिन के अंदर "
                  "(रविवार छोड़कर) सुबह, दोपहर या शाम।",
            "ta": "வணக்கம்! {brand} டெலிவரி ஆதரவு. பின்னர் வரச் சொன்னதாக குறிக்கப்பட்"
                  "டுள்ளது (AWB …{awb4}). எப்போது வர வேண்டும்? இன்று முதல் 3 நாட்களுக்"
                  "குள் (ஞாயிறு தவிர) காலை, மதியம் அல்லது மாலை.",
        },
        "ADDRESS_ISSUE": {
            "en": "Hello! This is {brand} delivery support. Your order (AWB …{awb4}) "
                  "couldn't be delivered because of an address problem. Please share "
                  "the complete address: house/flat number, street or locality, a "
                  "landmark, and the 6-digit pincode.",
            "hinglish": "Namaste! {brand} delivery support se bol rahe hain. Aapka "
                        "order (AWB …{awb4}) address ki wajah se deliver nahi ho paya. "
                        "Poora address bataiye: makan/flat number, gali ya area, koi "
                        "landmark, aur 6 anke wala pincode.",
            "hi": "नमस्ते! {brand} डिलीवरी सपोर्ट से बात हो रही है। आपका ऑर्डर "
                  "(AWB …{awb4}) पते की समस्या के कारण डिलीवर नहीं हो सका। कृपया पूरा "
                  "पता बताइए: मकान/फ्लैट नंबर, गली या इलाका, कोई लैंडमार्क और 6 अंकों "
                  "वाला पिनकोड।",
            "ta": "வணக்கம்! {brand} டெலிவரி ஆதரவு. முகவரி சிக்கலால் உங்கள் ஆர்டர் "
                  "(AWB …{awb4}) வழங்க முடியவில்லை. முழு முகவரியைப் பகிருங்கள்: "
                  "வீடு/பிளாட் எண், தெரு அல்லது பகுதி, ஒரு அடையாள மன்றம் (landmark) "
                  "மற்றும் 6 எண்கள் கொண்ட பின்கோடு.",
        },
        "COD_NOT_READY": {
            "en": "Hello! This is {brand} delivery support. Our courier came with "
                  "order AWB …{awb4} (₹{cod}) but cash wasn't available. You can pay "
                  "online instead — we'd send you a secure payment link from {brand} "
                  "— or we can plan a new delivery. What would you prefer?",
            "hinglish": "Namaste! {brand} delivery support se baat kar rahe hain. "
                        "Courier aapke order AWB …{awb4} (₹{cod}) ke saath aaya tha "
                        "lekin cash nahi tha. Aap online pay kar sakte hain — {brand} "
                        "ki taraf se ek secure payment link bhejenge — ya delivery "
                        "dusre din plan kar sakte hain. Kya pasand hai?",
            "hi": "नमस्ते! {brand} डिलीवरी सपोर्ट से बात हो रही है। कूरियर आपके ऑर्डर "
                  "AWB …{awb4} (₹{cod}) के साथ आया था लेकिन नकद उपलब्ध नहीं था। आप "
                  "ऑनलाइन भुगतान कर सकते हैं — {brand} की ओर से एक सुरक्षित पेमेंट "
                  "लिंक भेजेंगे — या डिलीवरी दूसरे दिन कर सकते हैं। आपकी क्या पसंद है?",
            "ta": "வணக்கம்! {brand} டெலிவரி ஆதரவு. கூரியர் AWB …{awb4} (₹{cod}) "
                  "ஆர்டருடன் வந்தார், ஆனால் பணம் இல்லை. ஆன்லைனில் செலுத்தலாம் — "
                  "{brand} நம்பிக்கையான பேமென்ட் லிங்க் அனுப்பும் — அல்லது டெலிவரியை "
                  "மறுநாள் திட்டமிடலாம். எதை விரும்புகிறீர்கள்?",
        },
        "CUSTOMER_REFUSED": {
            "en": "Hello! This is {brand} delivery support. Our courier says the "
                  "delivery for AWB …{awb4} was refused. Sometimes a family member "
                  "places the order — could you check? If you truly don't want the "
                  "shipment, just confirm and we'll mark it for return to the seller.",
            "hinglish": "Namaste! {brand} delivery support se baat kar rahe hain. "
                        "Courier ke hisaab se AWB …{awb4} ka delivery mana kar diya "
                        "gaya. Kabhi kabhi ghar ke kisi member ne order kiya hota hai "
                        "— ek baar check kariye? Agar aapko sach me nahi chahiye, to "
                        "confirm kar dijiye, hum return ke liye mark kar denge.",
            "hi": "नमस्ते! {brand} डिलीवरी सपोर्ट से बात हो रही है। कूरियर के अनुसार "
                  "AWB …{awb4} की डिलीवरी लेने से मना कर दिया गया। कभी-कभी घर के किसी "
                  "सदस्य ने ऑर्डर किया होता है — एक बार जाँच लीजिए? अगर सच में नहीं "
                  "चाहिए तो कन्फर्म कर दीजिए, हम रिटर्न के लिए मार्क कर देंगे।",
            "ta": "வணக்கம்! {brand} டெலிவரி ஆதரவு. AWB …{awb4} டெலிவரியை நிராகரித்த"
                  "தாக கூரியர் தெரிவித்தார். சில நேரங்களில் வீட்டில் யாராவது ஆர்டர் "
                  "செய்திருக்கலாம் — சரிபார்க்க முடியுமா? உண்மையில் வேண்டாம் என்றால் "
                  "உறுதிப்படுத்துங்கள், திரும்ப அனுப்ப குறித்துவிடுவோம்.",
        },
    },
    "opening_generic": {
        "en": "Hello! This is {brand} delivery support about your order (AWB …{awb4}). "
              "You can reply in English, हिंदी, Hinglish or தமிழ் — whatever is "
              "easiest. {context}",
        "hinglish": "Namaste! {brand} delivery support se baat kar rahe hain, aapke "
                    "order (AWB …{awb4}) ke baare me. Aap English, हिंदी, Hinglish ya "
                    "தமிழ் — jaise chahein, waise reply kariye. {context}",
        "hi": "नमस्ते! {brand} डिलीवरी सपोर्ट से बात हो रही है, आपके ऑर्डर "
              "(AWB …{awb4}) के बारे में। आप English, हिंदी, Hinglish या தமிழ் में "
              "जवाब दे सकते हैं। {context}",
        "ta": "வணக்கம்! {brand} டெலிவரி ஆதரவு, உங்கள் ஆர்டர் (AWB …{awb4}) "
              "பற்றி. English, हिंदी, Hinglish அல்லது தமிழில் பதிலளிக்கலாம். {context}",
    },
    "ask_missing_slot": {
        "en": "Got it — {date}. Which slot works best: morning, afternoon or evening?",
        "hinglish": "Theek hai — {date}. Subah, dopahar ya shaam — kaunsa time theek "
                    "rahega?",
        "hi": "ठीक है — {date}। सुबह, दोपहर या शाम — कौन सा समय सही रहेगा?",
        "ta": "சரி — {date}. காலை, மதியம் அல்லது மாலை — எந்த நேரம் சிறந்தது?",
    },
    "ask_missing_date": {
        "en": "Sure. Which day should we deliver? Today up to 3 days ahead, no "
              "Sundays.",
        "hinglish": "Theek hai. Kis din aayein? Aaj se 3 din ke andar, Sunday chhod "
                    "kar.",
        "hi": "ठीक है। किस दिन आएँ? आज से 3 दिन के अंदर, रविवार छोड़कर।",
        "ta": "சரி. எந்த நாள் வர வேண்டும்? இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர.",
    },
    "confirm_reattempt": {
        "en": "Just to confirm: deliver on {date_str} ({slot}) at {address}? Reply "
              "YES to confirm or tell me what to change.",
        "hinglish": "Ek baar confirm kar lein: {date_str} ({slot}) ko {address} par "
                    "deliver karein? YES likhiye ya bataiye kya badalna hai.",
        "hi": "एक बार पक्का कर लें: {date_str} ({slot}) को {address} पर डिलीवर करें? "
              "YES लिखें या बताइए क्या बदलना है।",
        "ta": "உறுதிப்படுத்தவும்: {date_str} ({slot}) அன்று {address} இல் வழங்க "
              "வேண்டுமா? YES என பதிலளிக்கவும் அல்லது மாற்றம் சொல்லுங்கள்.",
    },
    "confirm_address": {
        "en": "Please confirm the corrected address: {line1}"
              "{landmark_part}, {city} — {pincode}. Reply YES to confirm.",
        "hinglish": "Naya address confirm kar lijiye: {line1}{landmark_part}, {city} "
                    "— {pincode}. YES likhiye.",
        "hi": "कृपया सही पता कन्फर्म करें: {line1}{landmark_part}, {city} — "
              "{pincode}। YES लिखें।",
        "ta": "திருத்திய முகவரியை உறுதிப்படுத்துங்கள்: {line1}{landmark_part}, "
              "{city} — {pincode}. YES என பதிலளிக்கவும்.",
    },
    "confirm_prepaid": {
        "en": "We'll switch your order to prepaid and {brand}'s secure payment link "
              "will be shared here. Amount stays the same (₹{cod}). Reply YES to "
              "agree.",
        "hinglish": "Order prepaid kar dete hain aur {brand} ka secure payment link "
                    "yahin milega. Amount wahi rahega (₹{cod}). YES likhiye.",
        "hi": "हम ऑर्डर को प्रीपेड में बदल देंगे और {brand} का सुरक्षित पेमेंट लिंक "
              "यहीं मिलेगा। राशि वही रहेगी (₹{cod})। YES लिखें।",
        "ta": "ஆர்டரை ப்ரீபெய்டாக மாற்றுகிறோம், {brand} நம்பகமான பேமென்ட் லிங்க் "
              "இங்கே வரும். தொகை மாறாது (₹{cod}). YES என பதிலளிக்கவும்.",
    },
    "confirm_rto": {
        "en": "Understood. Shall I mark order AWB …{awb4} for return to the seller? "
              "Reply YES to confirm — the courier won't attempt again.",
        "hinglish": "Theek hai. Kya AWB …{awb4} ko seller ko return ke liye mark kar "
                    "doon? YES likhiye — courier phir nahi aayega.",
        "hi": "समझ गए। क्या AWB …{awb4} को विक्रेता को रिटर्न के लिए मार्क कर दूँ? "
              "YES लिखें — कूरियर दोबारा नहीं आएगा।",
        "ta": "புரிந்தது. AWB …{awb4} ஐ விற்பனையாளருக்குத் திரும்ப அனுப்ப "
              "குறிக்கவா? YES என பதிலளிக்கவும் — கூரியர் மீண்டும் வர மாட்டார்.",
    },
    "resolved_reattempt": {
        "en": "Done! Your delivery is re-scheduled for {date_str} ({slot}). The "
              "courier app now shows it. Thank you!",
        "hinglish": "Ho gaya! Delivery {date_str} ({slot}) ke liye fix ho gayi. "
                    "Courier app me dikh raha hai. Shukriya!",
        "hi": "हो गया! डिलीवरी {date_str} ({slot}) के लिए तय हो गई। कूरियर ऐप में "
              "दिख रहा है। धन्यवाद!",
        "ta": "முடிந்தது! டெலிவரி {date_str} ({slot}) அன்று திட்டமிடப்பட்டது. கூரியர் "
              "செயலியில் காட்டப்படும். நன்றி!",
    },
    "resolved_address": {
        "en": "Done! Your address has been updated. The courier will use this on the "
              "next run. Thank you!",
        "hinglish": "Ho gaya! Aapka address update ho gaya. Courier agli baar yahi "
                    "use karega. Shukriya!",
        "hi": "हो गया! आपका पता अपडेट हो गया। कूरियर अगली बार यही पता उपयोग करेगा। "
              "धन्यवाद!",
        "ta": "முடிந்தது! உங்கள் முகவரி புதுப்பிக்கப்பட்டது. கூரியர் அடுத்த முறை இதையே "
              "பயன்படுத்துவார். நன்றி!",
    },
    "resolved_prepaid": {
        "en": "Done! Your order is switched to prepaid. Secure payment link from "
              "{brand}: {link} — never share OTPs or card details with anyone.",
        "hinglish": "Ho gaya! Order prepaid ho gaya. {brand} ka secure payment link: "
                    "{link} — OTP ya card details kisi ko na dein.",
        "hi": "हो गया! ऑर्डर प्रीपेड हो गया। {brand} का सुरक्षित पेमेंट लिंक: {link} "
              "— OTP या कार्ड विवरण किसी से साझा न करें।",
        "ta": "முடிந்தது! ஆர்டர் ப்ரீபெய்ட் ஆனது. {brand} பேமென்ட் லிங்க்: {link} — "
              "OTP அல்லது கார்ட் விவரங்களை யாருடனும் பகிர வேண்டாம்.",
    },
    "resolved_rto": {
        "en": "Noted. The shipment is marked for return to the seller and won't be "
              "delivered again. Thank you for letting us know.",
        "hinglish": "Note kar liya. Shipment seller ko return ke liye mark ho gaya, "
                    "dobara delivery nahi aayegi. Bataane ke liye shukriya.",
        "hi": "नोट कर लिया। शिपमेंट विक्रेता को रिटर्न के लिए मार्क हो गया, दोबारा "
              "डिलीवरी नहीं आएगी। बताने के लिए धन्यवाद।",
        "ta": "குறித்துக்கொண்டோம். இந்த சிப்மென்ட் விற்பனையாளருக்குத் திரும்ப "
              "அனுப்ப மாற்றப்பட்டது; மீண்டும் டெலிவரி வராது. தெரிவித்ததற்கு நன்றி.",
    },
    "resolved_refusal_rto": {
        "en": "Thank you for confirming. The shipment is marked for return to the "
              "seller. We're sorry we couldn't complete this delivery.",
        "hinglish": "Confirm karne ke liye shukriya. Shipment seller ko return ke "
                    "liye mark ho gaya. Delivery puri na kar sake, iske liye maafi.",
        "hi": "कन्फर्म करने के लिए धन्यवाद। शिपमेंट विक्रेता को रिटर्न के लिए मार्क हो "
              "गया। डिलीवरी पूरी नहीं कर पाए, क्षमा करें।",
        "ta": "உறுதிப்படுத்தியதற்கு நன்றி. சிப்மென்ட் விற்பனையாளருக்குத் திரும்ப "
              "அனுப்ப மாற்றப்பட்டது. டெலிவரி முடிக்க முடியாததற்கு வருத்தம்.",
    },
    "opted_out": {
        "en": "Understood — you've been opted out. You will not receive any further "
              "messages from us.",
        "hinglish": "Theek hai — aap opt-out kar diye gaye. Ab aapko humari taraf se "
                    "koi message nahi aayega.",
        "hi": "समझ गए — आप ऑप्ट-आउट कर दिए गए हैं। अब आपको हमारी ओर से कोई संदेश नहीं "
              "आएगा।",
        "ta": "புரிந்தது — நீங்கள் வெளியேற்றப்பட்டீர்கள் (opt-out). இனி எந்தச் "
              "செய்தியும் அனுப்பப்படாது.",
    },
    "abusive_close": {
        "en": "We're sorry this has been frustrating. I'll stop here — our support "
              "team can help you any time on this number. No further automated "
              "messages from me.",
        "hinglish": "Maafi ki yeh jhunjhulahat hui. Main yahin rukta hoon — support "
                    "team is number pe kabhi madad karegi. Ab mera koi automated "
                    "message nahi aayega.",
        "hi": "इस परेशानी के लिए क्षमा चाहते हैं। मैं यहीं रुकता हूँ — सपोर्ट टीम इसी "
              "नंबर पर कभी भी मदद करेगी। अब मेरा कोई स्वचालित संदेश नहीं आएगा।",
        "ta": "இந்த சிரமத்திற்கு வருந்துகிறோம். இத்துடன் நிறுத்துகிறேன் — ஆதரவு குழு "
              "இந்த எண்ணில் எப்போதும் உதவும். இனி எந்தத் தானியங்கிச் செய்தியும் "
              "வராது.",
    },
    "redirect": {
        "en": "That's outside what I can help with here — let's sort your delivery "
              "for AWB …{awb4} first. {context}",
        "hinglish": "Woh is baat chat se bahar hai — pehle AWB …{awb4} ki delivery "
                    "sort karte hain. {context}",
        "hi": "वह इस बातचीत के दायरे से बाहर है — पहले AWB …{awb4} की डिलीवरी देख "
              "लें। {context}",
        "ta": "அது இந்த உரையாடலின் எல்லைக்கு வெளியே — முதலில் AWB …{awb4} டெலிவரியை "
              "முடித்துவிடுவோம். {context}",
    },
    "no_promise": {
        "en": "I'm sorry, but I can't offer discounts, refunds or free delivery — "
              "that's a firm policy. I can re-schedule the delivery or, if you don't "
              "want the order, mark it for return. What would you like?",
        "hinglish": "Maaf kijiye, discount, refund ya free delivery offer nahi kar "
                    "sakte — yeh pakki policy hai. Main delivery doosre din kar sakta "
                    "hoon, ya order nahi chahiye to return mark kar doon. Kya karna "
                    "hai?",
        "hi": "क्षमा करें, छूट, रिफंड या फ्री डिलीवरी ऑफर नहीं कर सकते — यह सख्त नीति "
              "है। मैं डिलीवरी दूसरे दिन कर सकता हूँ, या ऑर्डर न चाहिए तो रिटर्न के "
              "लिए मार्क कर सकता हूँ। आप क्या चाहेंगे?",
        "ta": "மன்னிக்கவும், தள்ளுபடி, ரீஃபண்ட் அல்லது இலவச டெலிவரி தர முடியாது — "
              "இது உறுதியான கொள்கை. டெலிவரியை மறுநாள் திட்டமிடலாம், அல்லது ஆர்டர் "
              "வேண்டாம் என்றால் திரும்ப அனுப்ப குறிக்கலாம். என்ன செய்ய வேண்டும்?",
    },
    "not_ordered_clarify": {
        "en": "Sorry for the confusion. Did a family member perhaps place this "
              "order? If it really wasn't you and you don't want it, just say "
              "confirm and I'll mark it for return.",
        "hinglish": "Confusion ke liye maafi. Shayad ghar ke kisi member ne order "
                    "kiya ho? Agar aapne sach me nahi kiya aur nahi chahiye, to "
                    "\"confirm\" boliye — return mark kar denge.",
        "hi": "उलझने के लिए क्षमा। शायद घर के किसी सदस्य ने ऑर्डर किया हो? अगर आपने "
              "सच में नहीं किया और नहीं चाहिए, तो 'confirm' कहिए — रिटर्न मार्क कर "
              "देंगे।",
        "ta": "குழப்பத்திற்கு மன்னிக்கவும். வீட்டில் யாராவது ஆர்டர் செய்திருக்கலாம்? "
              "நீங்கள் செய்யவில்லை என்று உறுதி, வேண்டாம் என்றால் 'உறுதி' என "
              "சொல்லுங்கள் — திரும்ப அனுப்ப மாற்றுவோம்.",
    },
    "bad_date_sunday": {
        "en": "Sorry, we don't deliver on Sundays. Please pick another day (today up "
              "to 3 days ahead).",
        "hinglish": "Maaf kijiye, Sunday delivery nahi hoti. Doosra din bataiye (aaj "
                    "se 3 din ke andar).",
        "hi": "क्षमा करें, रविवार को डिलीवरी नहीं होती। कृपया दूसरा दिन बताइए (आज से 3 "
              "दिन के अंदर)।",
        "ta": "மன்னிக்கவும், ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. வேறு நாள் சொல்லுங்கள் "
              "(இன்று முதல் 3 நாட்களுக்குள்).",
    },
    "bad_date_range": {
        "en": "That date is outside our window — we can deliver today up to 3 days "
              "ahead (no Sundays). Which day works?",
        "hinglish": "Yeh date window se bahar hai — aaj se 3 din ke andar (Sunday "
                    "chhod kar) hi de sakte hain. Kaunsa din theek hai?",
        "hi": "यह तारीख हमारी सीमा से बाहर है — आज से 3 दिन के अंदर (रविवार छोड़कर) ही "
              "दे सकते हैं। कौन सा दिन ठीक है?",
        "ta": "இந்தத் தேதி எங்கள் கால அளவுக்கு வெளியே — இன்று முதல் 3 நாட்களுக்குள் "
              "(ஞாயிறு தவிர) மட்டும். எந்த நாள் சரி?",
    },
    "bad_pincode": {
        "en": "The pincode looks incomplete — Indian pincodes are 6 digits (you "
              "wrote {given}). Could you re-check and send the full 6-digit pincode?",
        "hinglish": "Pincode adhoora lag raha hai — 6 anke hone chahiye (aapne "
                    "{given} likha). Dobara check karke poora 6 anke wala pincode "
                    "bhejiye.",
        "hi": "पिनकोड अधूरा लग रहा है — भारतीय पिनकोड 6 अंक के होते हैं (आपने {given} "
              "लिखा)। कृपया दोबारा जाँच कर पूरा 6 अंकों वाला पिनकोड भेजिए।",
        "ta": "பின்கோடு முழுமையாக இல்லை — இந்திய பின்கோடு 6 எண்கள் (நீங்கள் {given} "
              "என எழுதியது). மீண்டும் சரிபார்த்து முழு 6 எண் பின்கோடு அனுப்புங்கள்.",
    },
    "unserviceable_pincode": {
        "en": "Sorry, {pin} is not in our delivery network. We can deliver to your "
              "original pincode {orig}, or mark the order for return. What would you "
              "like?",
        "hinglish": "Maaf kijiye, {pin} hamari delivery network me nahi hai. Original "
                    "pincode {orig} par de sakte hain, ya order return mark kar "
                    "sakte hain. Kya karna hai?",
        "hi": "क्षमा करें, {pin} हमारी डिलीवरी नेटवर्क में नहीं है। हम मूल पिनकोड "
              "{orig} पर डिलीवर कर सकते हैं, या ऑर्डर रिटर्न के लिए मार्क कर सकते "
              "हैं। आप क्या चाहेंगे?",
        "ta": "மன்னிக்கவும், {pin} எங்கள் டெலிவரி நெட்வொர்க்கில் இல்லை. அசல் "
              "பின்கோடு {orig} இல் வழங்கலாம், அல்லது திரும்ப அனுப்ப குறிக்கலாம். "
              "என்ன செய்ய வேண்டும்?",
    },
    "reminder": {
        "en": "Quick reminder about your {brand} delivery (AWB …{awb4}) that missed "
              "you: reply here and we'll sort it out — new time, address fix, or "
              "pay online.",
        "hinglish": "Chhoti reminder — aapki {brand} delivery (AWB …{awb4}) miss ho "
                    "gayi thi. Yahin reply kariye — naya time, address theek, ya "
                    "online payment.",
        "hi": "छोटा स्मरण — आपकी {brand} डिलीवरी (AWB …{awb4}) छूट गई थी। यहीं जवाब "
              "दें — नया समय, पता सुधार, या ऑनलाइन भुगतान।",
        "ta": "நினைவூட்டல் — உங்கள் {brand} டெலிவரி (AWB …{awb4}) தவறியது. இங்கே "
              "பதிலளியுங்கள் — புதிய நேரம், முகவரி திருத்தம், அல்லது ஆன்லைன் "
              "பேமென்ட்.",
    },
    "clarify": {
        "en": "Sorry, I didn't fully catch that. {context}",
        "hinglish": "Maaf kijiye, poora samajh nahi aaya. {context}",
        "hi": "क्षमा करें, पूरी बात समझ नहीं आई। {context}",
        "ta": "மன்னிக்கவும், முழுமையாகப் புரியவில்லை. {context}",
    },
    "context_when": {
        "en": "When should we deliver? (today up to 3 days ahead, no Sundays; "
              "morning/afternoon/evening)",
        "hinglish": "Kab deliver karein? (aaj se 3 din, Sunday chhod kar; "
                    "subah/dopahar/shaam)",
        "hi": "कब डिलीवर करें? (आज से 3 दिन, रविवार छोड़कर; सुबह/दोपहर/शाम)",
        "ta": "எப்போது டெலிவரி வேண்டும்? (இன்று முதல் 3 நாட்கள், ஞாயிறு தவிர; "
              "காலை/மதியம்/மாலை)",
    },
    "context_address": {
        "en": "Please share the full address: house/flat number, street, landmark "
              "and 6-digit pincode.",
        "hinglish": "Poora address bataiye: makan/flat number, gali, landmark aur 6 "
                    "anke wala pincode.",
        "hi": "पूरा पता बताइए: मकान/फ्लैट नंबर, गली, लैंडमार्क और 6 अंकों वाला "
              "पिनकोड।",
        "ta": "முழு முகவரி சொல்லுங்கள்: வீடு/பிளாட் எண், தெரு, அடையாளம், 6 எண் "
              "பின்கோடு.",
    },
    "context_prepaid": {
        "en": "Would you like to pay online (we send a secure {brand} payment link) "
              "or should we plan a new delivery?",
        "hinglish": "Online pay karna hai ({brand} ka secure link bhejenge) ya "
                    "delivery doosre din plan karein?",
        "hi": "ऑनलाइन भुगतान करना चाहेंगे ({brand} का सुरक्षित लिंक भेजेंगे) या "
              "डिलीवरी दूसरे दिन तय करें?",
        "ta": "ஆன்லைனில் செலுத்தவா ({brand} நம்பக லிங்க் அனுப்புகிறோம்) அல்லது "
              "டெலிவரியை மறுநாள் திட்டமிடவா?",
    },
    "context_rto": {
        "en": "If you don't want the order, say 'confirm' and I'll mark it for "
              "return; otherwise tell me when to deliver.",
        "hinglish": "Order nahi chahiye to 'confirm' boliye — return mark kar "
                    "denge; warna bataiye kab deliver karein.",
        "hi": "ऑर्डर नहीं चाहिए तो 'confirm' कहिए — रिटर्न मार्क कर देंगे; वरना बताइए "
              "कब डिलीवर करें।",
        "ta": "ஆர்டர் வேண்டாம் என்றால் 'உறுதி' என்க — திரும்ப அனுப்ப மாற்றுவோம்; "
              "இல்லை என்றால் எப்போது வர வேண்டும் என்று சொல்லுங்கள்.",
    },
    "escalated": {
        "en": "Our team will call you shortly about your delivery. (This is the last "
              "automated message.)",
        "hinglish": "Hamari team jaldi hi aapko call karegi. (Yeh aakhri automated "
                    "message hai.)",
        "hi": "हमारी टीम शीघ्र ही आपको कॉल करेगी। (यह अंतिम स्वचालित संदेश है।)",
        "ta": "எங்கள் குழு விரைவில் உங்களைத் தொடர்பு கொள்ளும். (இது கடைசி "
              "தானியங்கிச் செய்தி.)",
    },
    "slot_passed": {
        "en": "That {slot} slot for today has already passed. Would you prefer a later "
              "slot today or another day (up to 3 days ahead, except Sunday)?",
        "hinglish": "Aaj ka {slot} slot nikal chuka hai. Aaj baad ka time ya agle 3 din "
                    "(Sunday chhod kar) me se koi din bataiye.",
        "hi": "आज का {slot} स्लॉट निकल चुका है। आज बाद का समय या अगले 3 दिनों "
              "(रविवार छोड़कर) में से कोई दिन बताइए।",
        "ta": "இன்றைய {slot} நேரம் முடிந்துவிட்டது. இன்றைய அடுத்த நேரம் அல்லது "
              "அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) வேறு நாள் சொல்லுங்கள்.",
    },
    "human_handoff": {
        "en": "Sure — I'm connecting you with our operations team right away. An agent "
              "will reply here shortly.",
        "hinglish": "Bilkul — main aapki chat hamari operations team ko transfer kar raha "
                    "hoon. Agent jaldi hi yahin reply karega.",
        "hi": "बिल्कुल — मैं आपकी चैट हमारी ऑपरेशंस टीम को भेज रहा हूँ। एजेंट शीघ्र "
              "ही यहीं जवाब देंगे।",
        "ta": "சரி — உங்கள் உரையாடலை எங்கள் குழுவிடம் இணைக்கிறேன். ஒருவர் விரைவில் "
              "இங்கே பதிலளிப்பார்.",
    },
    "clarify_conflict": {
        "en": "Just to be sure before I update your shipment — {question}",
        "hinglish": "Update karne se pehle pakka kar lein — {question}",
        "hi": "अपडेट करने से पहले पक्का कर लें — {question}",
        "ta": "மாற்றுவதற்கு முன் உறுதிப்படுத்தவும் — {question}",
    },
}

CONTEXT_BY_REASON = {
    "CUSTOMER_NOT_REACHABLE": "context_when",
    "FUTURE_DELIVERY_REQUESTED": "context_when",
    "ADDRESS_ISSUE": "context_address",
    "COD_NOT_READY": "context_prepaid",
    "CUSTOMER_REFUSED": "context_rto",
}

SLOT_LABEL = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}


def get(key: str, lang: str, reason: str | None = None, **kw) -> str:
    """Fetch a template in the best-matching language (falls back to English)."""
    lang = lang if lang in LANGUAGES else "en"
    tpl = None
    if reason and key == "opening":
        tpl = T["opening"].get(reason, {}).get(lang)
    if tpl is None:
        entry = T[key]
        if isinstance(entry, dict):
            tpl = entry.get(lang) or entry.get("en")
        else:
            tpl = entry
    out = tpl or ""
    try:
        return out.format(**kw)
    except (KeyError, IndexError):
        return out


def context_for(reason: str, lang: str, **kw) -> str:
    kw.setdefault("brand", "Dellivery")
    key = CONTEXT_BY_REASON.get(reason, "context_when")
    return get(key, lang, **kw)


def date_str(date, lang: str) -> str:
    """Human date, e.g. 'Tue, 23 Dec'."""
    s = date.strftime("%a, %d %b")
    if lang == "hi":
        return date.strftime("%d.%m")
    if lang in ("ta", "hinglish"):
        return s
    return s
