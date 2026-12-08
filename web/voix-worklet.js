/* Capture micro dans le thread audio.
 *
 * Un AudioWorklet tourne sur le thread audio temps reel : il n'est pas
 * interrompu par le rendu de la page, contrairement au ScriptProcessorNode
 * qu'il remplace. C'est ce qui evite les trous dans l'enregistrement quand
 * l'interface s'anime.
 *
 * On accumule ici par paquets d'environ 100 ms plutot que d'envoyer les
 * blocs de 128 echantillons du moteur audio : cela divise par cinquante le
 * nombre de messages entre les deux threads.
 */

class CaptureMicro extends AudioWorkletProcessor {
  constructor() {
    super();
    // sampleRate est fourni par le moteur audio (48000 le plus souvent).
    this._taille = Math.round(sampleRate * 0.1);
    this._tampon = new Float32Array(this._taille);
    this._rempli = 0;
  }

  process(entrees) {
    const canal = entrees[0] && entrees[0][0];
    if (!canal) return true;

    let lu = 0;
    while (lu < canal.length) {
      const place = this._taille - this._rempli;
      const n = Math.min(place, canal.length - lu);
      this._tampon.set(canal.subarray(lu, lu + n), this._rempli);
      this._rempli += n;
      lu += n;

      if (this._rempli === this._taille) {
        // Copie : le tampon est reutilise immediatement apres.
        this.port.postMessage(this._tampon.slice(0));
        this._rempli = 0;
      }
    }
    return true;
  }
}

registerProcessor("capture-micro", CaptureMicro);
