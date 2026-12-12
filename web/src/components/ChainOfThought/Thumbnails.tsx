import { X, ZoomIn, ZoomOut } from 'lucide-solid'
import { createMemo, createSignal, For, onMount, Show } from 'solid-js'
import { Portal } from 'solid-js/web'
import { t } from '../../i18n'
import type { ChainOfThoughtActions, ImageOutput, ToolStep } from './types'

function Viewer(props: { image: ImageOutput; close: () => void }) {
  let dialog!: HTMLDialogElement
  const [zoomed, setZoomed] = createSignal(false)
  onMount(() => dialog.showModal())

  return (
    <Portal>
      <dialog class="cot-viewer" ref={dialog} aria-label={props.image.alt}
        onClose={props.close} onClick={event => {
          if (event.target === dialog) dialog.close()
        }}>
        <div class="cot-photo">
          <img src={props.image.src} alt={props.image.alt} classList={{ zoomed: zoomed() }}
            onClick={() => setZoomed(!zoomed())} />
        </div>
        <div class="cot-photo-tools">
          <button type="button" aria-label={t(zoomed() ? 'Image.ZoomOut' : 'Image.ZoomIn')} onClick={() => setZoomed(!zoomed())}>
            <Show when={zoomed()} fallback={<ZoomIn />}><ZoomOut /></Show>
          </button>
          <button type="button" aria-label={t('Common.Close')} onClick={() => dialog.close()}><X /></button>
        </div>
      </dialog>
    </Portal>
  )
}

export function Thumbnails(props: { step: ToolStep; actions?: ChainOfThoughtActions }) {
  const images = createMemo(() => props.step.output?.filter(item => item.type === 'image'))
  const [current, setCurrent] = createSignal<ImageOutput>()
  return (
    <Show when={images()?.length}>
      <div class="cot-images">
        <For each={images()}>
          {image => (
            <button type="button" onClick={() => {
              if (props.actions?.onOpenImage) props.actions.onOpenImage(image, props.step)
              else setCurrent(image)
            }}>
              <img alt={image.alt} src={image.src} loading="lazy" />
            </button>
          )}
        </For>
      </div>
      <Show when={current()} keyed>
        {image => <Viewer image={image} close={() => setCurrent(undefined)} />}
      </Show>
    </Show>
  )
}
