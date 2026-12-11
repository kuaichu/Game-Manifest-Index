const icon = (path: string) => new URL(`./assets/icons/${path}`, import.meta.url).href;

// NTE: official 300px touch icon, https://nte.perfectworld.com/public/images/icon.png
// PNS: official APK application icon, res/mipmap-xxxhdpi/icon.png (192px).
// APK URL is published by https://download.kurogames.com/pns/official/cn/zh-Hans/android_app.json
// Arknights: official APK application icon, res/mipmap-xxxhdpi/app_icon.png (192px).
// APK URL is published by https://launcher.hypergryph.com/game/latest/GzD1CpaWgmSq1wew/1/1
// Petit Planet: official HoYoPlay hyg_cn (ERYDdvf0w8) display icon.
// https://launcher-webstatic.mihoyo.com/launcher-public/2026/08/10/d4007346c4d65fa3eafbadc399cbd438_5541275088734790296.png
// Silver Palace: official 180px touch icon, https://silverpalace.leyuansu.com/apple-touch-icon.png
export const gameIcons: Record<string, string> = {
  abc: icon("abc.jpg"), arknights: icon("arknights.png"),
  azurpromilia: icon("azurpromilia.jpg"), bh2: icon("bh2.jpg"),
  bh3: icon("bh3.png"), endfield: icon("endfield.svg"),
  hk4e: icon("hk4e.png"), hkrpg: icon("hkrpg.png"),
  hyg: icon("hyg.png"),
  nap: icon("nap.png"), nte: icon("nte.png"),
  p5x: icon("p5x.jpg"), pns: icon("pns.png"),
  silverpalace: icon("silverpalace.png"),
  tof: icon("tof.jpg"), wuwa: icon("wuwa.png"),
};
