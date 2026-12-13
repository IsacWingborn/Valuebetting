# Valuebetting

En egen sida för att analysera fotbollsmatcher och hitta värde i oddsen.

- **Sidan** ligger i `docs/` och publiceras med GitHub Pages.
- **Datan** hämtas automatiskt från [football-data.co.uk](https://www.football-data.co.uk/) två gånger per dygn av flödet `.github/workflows/update-data.yml` och sparas i `docs/data/`.

## Vad som hämtas

- 22 europeiska ligor med resultat, hörnor, kort, skott, xG, domare och odds (England fyra divisioner plus National League, Skottland, Tyskland, Italien, Spanien, Frankrike, Belgien, Nederländerna, Portugal, Turkiet, Grekland).
- Allsvenskan, Eliteserien, Superligaen och Veikkausliiga med resultat och odds (ingen hörn- eller kortstatistik finns i källan).
- Kommande matcher med snittodds.

## Kör hämtningen för hand

Gå till fliken **Actions**, välj **Uppdatera matchdata** och klicka på **Run workflow**.

## Modellen

Poisson-modell med anfalls- och försvarsstyrka per lag (hemmalaget på hemmaplan, bortalaget på bortaplan), vägd mot ligasnittet som fyra extra genomsnittliga matcher. Värde = modellens chans × odds − 1.
