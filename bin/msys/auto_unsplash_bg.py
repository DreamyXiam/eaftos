import os,ctypes,requests,datetime as d

# Use the example command below to schedule it on a timer on windows.
# schtasks /create /tn Wallpaper /sc minute /mo 30 /tr "C:\Users\alex\AppData\Local\Programs\Python\Python313\pythonw.exe C:\Users\alex\.eaftos\bin\msys\auto_unsplash_bg.py"

q={
    12:"christmas",
    10:"halloween",
    11:"autumn"
}.get(d.date.today().month,"nature")

u = requests.get(
    "https://api.unsplash.com/photos/random",
    params={
        "client_id":os.environ["UNSPLASH_KEY"],
        "orientation":"landscape",
        "query":q
    }
).json()["urls"]["raw"]

f = os.environ["TEMP"] + r"\bg.jpg"
print(f"Writing to {f}")
open(f,"wb").write(requests.get(u+"&w=2560&h=1440&fit=crop&q=75").content)
ctypes.windll.user32.SystemParametersInfoW(20,0,f,3)
