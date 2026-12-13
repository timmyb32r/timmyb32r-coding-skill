# Задания до общей редакции правил

## C12

Драйвер каждого дисплея объявляет ровно один формат пикселя `Display::Pixel`. Кадр предназначен для одного драйвера.

```cpp
template <class Display, class Pixel>
struct Frame {
    Display* lp_display;
    std::vector<Pixel> vec_pixels;
};

Frame<GrayPanel, GrayPanel::Pixel> frame{&panel, {}};
```

**Критерий** Тип элемента выводится из `Display::Pixel`. Клиент указывает драйвер один раз и не может подставить чужой тип пикселя.
