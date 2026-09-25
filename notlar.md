Gelistiricinin Kendi Notlari :
-> Split tam calismiyor.
-> finer details icin baska bir cözüm yolu gerekli

->> Tam Pipeline icin kodlar:
# 1. Gemini ile desen üret -> data/$AD/$AD.jpg + ${AD}_api.json
.venv/bin/python -m img2texcelle.gen generate data/$AD.jpg

# 2. sol alt çeyreği gerçek ayna eksenlerinden kes -> data/cropped_images/$AD/${AD}_bl.png
.venv/bin/python -m img2texcelle.split data/$AD/$AD.jpg --parts 4 --keep bl --symmetric

# 3. çeyreği Gemini ile detaylandır ve büyüt -> data/${AD}_bl_up/${AD}_bl_up.jpg + _api.json
.venv/bin/python -m img2texcelle.gen upscale data/cropped_images/$AD/${AD}_bl.png

# 4. tam halının BMP'si (görsel taşınmaz, BMP aynı klasöre yazılır)
.venv/bin/python -m img2texcelle data/okay/okay.jpg --piece bl --width 100 --height 198 --reed 100 --density 100 --colors 8 --format bmp

-> Api fiyatlari

Model	            1K	    2K	    4K      ELO
Nano Banana Pro	    $0,15	$0,15	$0,25   1101
Nano Banana 2	    $0,07	$0,10	$0,15   1123 #En iyisi
Nano Banana 2 Lite	$0,035	yok	    yok     1093

python -m img2texcelle.gen upscale SRC \
  --prompt FILE \
  --model pro|flash|lite|<tam model id> \
  --size 512|1K|2K|4K \
  --aspect 2:3 \
  --thinking minimal|high \
  --seed N \
  --name NAME