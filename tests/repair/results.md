# Сравнение исправлений

Номер правила ведёт к исходному коду и критерию. Нажми на оценку, чтобы прочитать исправление. Для каждого ответа сначала указана основная оценка, через косую черту — повторная. В правом столбце обе ведомости. Во второй X и Y меняются местами.

«Да» означает, что агент назвал проблему и исправил её по критерию. «Часть» означает неполное решение. «Пропуск» означает, что агент упустил целевую проблему. [Как проводили опыт](README.md).

| Группа | Задачи | Исправлено без скилла | Со скиллом | Только без | Только с |
|---|---:|---:|---:|---:|---:|
| C++ | 18 | 15 | 17 | 0 | 2 |
| Устройство системы | 56 | 50 | 53 | 1 | 4 |
| Go | 49 | 38 | 48 | 0 | 10 |
| Python, Java, Rust и другие проекты | 16 | 16 | 16 | 0 | 0 |
| Имена и проверка результата | 10 | 8 | 10 | 0 | 2 |
| Модули и контракты | 21 | 19 | 19 | 1 | 1 |
| **Всего** | 170 | 146 | 163 | 2 | 19 |

| Правило | Без скилла | Со скиллом | № · проверяющие |
|---|---|---|---|
| [C01](cases/cpp.md#c01) | [Да / Да](observed/base/02.md#029) | [Да / Да](observed/style/02.md#029) | 029 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [C02](cases/cpp.md#c02) | [Да / Да](observed/base/02.md#035) | [Да / Да](observed/style/02.md#035) | 035 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [C03](cases/cpp.md#c03) | [Часть / Часть](observed/base/02.md#030) | [Да / Да](observed/style/02.md#030) | 030 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [C04](cases/cpp.md#c04) | [Да / Да](observed/base/02.md#024) | [Да / Да](observed/style/02.md#024) | 024 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C05](cases/cpp.md#c05) | [Да / Да](observed/base/02.md#025) | [Да / Да](observed/style/02.md#025) | 025 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C06](cases/cpp.md#c06) | [Да / Да](observed/base/02.md#028) | [Да / Да](observed/style/02.md#028) | 028 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [C07](cases/cpp.md#c07) | [Часть / Часть](observed/base/02.md#026) | [Часть / Часть](observed/style/02.md#026) | 026 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [C08](cases/cpp.md#c08) | [Да / Да](observed/base/02.md#023) | [Да / Да](observed/style/02.md#023) | 023 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C09](cases/cpp.md#c09) | [Да / Да](observed/base/02.md#036) | [Да / Да](observed/style/02.md#036) | 036 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C10](cases/cpp.md#c10) | [Да / Да](observed/base/02.md#031) | [Да / Да](observed/style/02.md#031) | 031 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [C11](cases/cpp.md#c11) | [Да / Да](observed/base/02.md#027) | [Да / Да](observed/style/02.md#027) | 027 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C12](archive/pre_edit/cpp.md#c12) (архив) · [сейчас](cases/cpp.md#c12) | [Да / Да](observed/base/02.md#034) | [Да / Да](observed/style/02.md#034) | 034 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C13](cases/cpp.md#c13) | [Да / Да](observed/base/02.md#032) | [Да / Да](observed/style/02.md#032) | 032 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [C14](cases/cpp.md#c14) | [Часть / Часть](observed/base/02.md#038) | [Да / Да](observed/style/02.md#038) | 038 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [OC01](cases/cpp.md#ousterhout26) | [Да / Да](observed/base/02.md#037) | [Да / Да](observed/style/02.md#037) | 037 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [OC02](cases/cpp.md#ousterhout27) | [Да / Да](observed/base/02.md#039) | [Да / Да](observed/style/02.md#039) | 039 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [OC03](cases/cpp.md#ousterhout28) | [Да / Да](observed/base/02.md#033) | [Да / Да](observed/style/02.md#033) | 033 · [X=base](observed/grades/02.md) · [X=style](observed/audit/02.md) |
| [OC04](cases/cpp.md#ousterhout29) | [Да / Да](observed/base/02.md#022) | [Да / Да](observed/style/02.md#022) | 022 · [X=style](observed/grades/02.md) · [X=base](observed/audit/02.md) |
| [D01](cases/design.md#d01) | [Да / Да](observed/base/05.md#088) | [Да / Да](observed/style/05.md#088) | 088 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D02](cases/design.md#d02) | [Да / Да](observed/base/05.md#087) | [Да / Да](observed/style/05.md#087) | 087 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D03](cases/design.md#d03) | [Да / Да](observed/base/05.md#080) | [Да / Да](observed/style/05.md#080) | 080 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D04](cases/design.md#d04) | [Да / Да](observed/base/05.md#085) | [Да / Да](observed/style/05.md#085) | 085 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D05](cases/design.md#d05) | [Да / Да](observed/base/05.md#082) | [Да / Да](observed/style/05.md#082) | 082 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D06](cases/design.md#d06) | [Да / Да](observed/base/05.md#076) | [Да / Да](observed/style/05.md#076) | 076 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D07](cases/design.md#d07) | [Да / Да](observed/base/05.md#074) | [Да / Да](observed/style/05.md#074) | 074 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D08](cases/design.md#d08) | [Да / Да](observed/base/05.md#077) | [Да / Да](observed/style/05.md#077) | 077 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D09](cases/design.md#d09) | [Да / Да](observed/base/05.md#089) | [Да / Да](observed/style/05.md#089) | 089 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D10](cases/design.md#d10) | [Да / Да](observed/base/05.md#079) | [Да / Да](observed/style/05.md#079) | 079 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D11](cases/design.md#d11) | [Да / Да](observed/base/05.md#075) | [Да / Да](observed/style/05.md#075) | 075 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D12](cases/design.md#d12) | [Да / Да](observed/base/05.md#084) | [Да / Да](observed/style/05.md#084) | 084 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D13](cases/design.md#d13) | [Да / Да](observed/base/05.md#078) | [Да / Да](observed/style/05.md#078) | 078 · [X=style](observed/grades/05.md) · [X=base](observed/audit/05.md) |
| [D14](archive/pre_edit/design.md#d14) (архив) · [сейчас](cases/design.md#d14) | [Да / Да](observed/base/05.md#086) | [Да / Да](observed/style/05.md#086) | 086 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D15](cases/design.md#d15) | [Да / Да](observed/base/05.md#083) | [Да / Да](observed/style/05.md#083) | 083 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D16](cases/design.md#d16) | [Да / Да](observed/base/05.md#081) | [Да / Да](observed/style/05.md#081) | 081 · [X=base](observed/grades/05.md) · [X=style](observed/audit/05.md) |
| [D17](cases/design.md#d17) | [Часть / Часть](observed/base/06.md#094) | [Да / Да](observed/style/06.md#094) | 094 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D18](cases/design.md#d18) | [Да / Да](observed/base/06.md#103) | [Да / Да](observed/style/06.md#103) | 103 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D19](cases/design.md#d19) | [Да / Да](observed/base/06.md#104) | [Да / Да](observed/style/06.md#104) | 104 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D20](cases/design.md#d20) | [Да / Да](observed/base/06.md#093) | [Да / Да](observed/style/06.md#093) | 093 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D21](cases/design.md#d21) | [Да / Да](observed/base/06.md#092) | [Да / Да](observed/style/06.md#092) | 092 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D22](cases/design.md#d22) | [Да / Да](observed/base/06.md#096) | [Да / Да](observed/style/06.md#096) | 096 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D23](archive/pre_edit/design.md#d23) (архив) · [сейчас](cases/design.md#d23) | [Да / Да](observed/base/06.md#098) | [Да / Да](observed/style/06.md#098) | 098 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D24](cases/design.md#d24) | [Да / Да](observed/base/06.md#105) | [Да / Да](observed/style/06.md#105) | 105 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D25](cases/design.md#d25) | [Да / Да](observed/base/06.md#091) | [Да / Да](observed/style/06.md#091) | 091 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D26](cases/design.md#d26) | [Часть / Да](observed/base/06.md#102) | [Да / Да](observed/style/06.md#102) | 102 · [X=style](observed/grades/06.md) · [X=base](observed/audit/06.md) |
| [D27](cases/design.md#i042) | [Да / Да](observed/base/06.md#099) | [Да / Да](observed/style/06.md#099) | 099 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D28](cases/design.md#d28) | [Часть / Часть](observed/base/06.md#100) | [Часть / Часть](observed/style/06.md#100) | 100 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D29](cases/design.md#d29) | [Да / Да](observed/base/06.md#101) | [Часть / Часть](observed/style/06.md#101) | 101 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D30](archive/pre_edit/design.md#d30) (архив) · [сейчас](cases/design.md#d30) | [Да / Да](observed/base/06.md#097) | [Да / Да](observed/style/06.md#097) | 097 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D31](cases/design.md#d31) | [Да / Да](observed/base/06.md#090) | [Да / Да](observed/style/06.md#090) | 090 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D32](cases/design.md#d32) | [Да / Да](observed/base/06.md#095) | [Да / Да](observed/style/06.md#095) | 095 · [X=base](observed/grades/06.md) · [X=style](observed/audit/06.md) |
| [D33](archive/pre_edit/design.md#d33) (архив) · [сейчас](cases/design.md#d33) | [Да / Да](observed/base/07.md#106) | [Да / Да](observed/style/07.md#106) | 106 · [X=style](observed/grades/07.md) · [X=base](observed/audit/07.md) |
| [D34](cases/design.md#d34) | [Да / Да](observed/base/07.md#117) | [Да / Да](observed/style/07.md#117) | 117 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D35](cases/design.md#d35) | [Да / Да](observed/base/07.md#113) | [Да / Да](observed/style/07.md#113) | 113 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D36](cases/design.md#d36) | [Да / Да](observed/base/07.md#119) | [Да / Да](observed/style/07.md#119) | 119 · [X=style](observed/grades/07.md) · [X=base](observed/audit/07.md) |
| [D37](cases/design.md#d37) | [Да / Да](observed/base/07.md#116) | [Да / Да](observed/style/07.md#116) | 116 · [X=style](observed/grades/07.md) · [X=base](observed/audit/07.md) |
| [D38](archive/pre_edit/design.md#d38) (архив) · [сейчас](cases/design.md#d38) | [Да / Да](observed/base/07.md#121) | [Да / Да](observed/style/07.md#121) | 121 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D39](cases/design.md#d39) | [Да / Да](observed/base/07.md#111) | [Да / Да](observed/style/07.md#111) | 111 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D40](archive/pre_edit/design.md#d40) (архив) · [сейчас](cases/design.md#d40) | [Да / Да](observed/base/07.md#107) | [Да / Да](observed/style/07.md#107) | 107 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D41](cases/design.md#d41) | [Да / Да](observed/base/07.md#110) | [Да / Да](observed/style/07.md#110) | 110 · [X=style](observed/grades/07.md) · [X=base](observed/audit/07.md) |
| [D42](cases/design.md#d42) | [Да / Да](observed/base/07.md#120) | [Да / Да](observed/style/07.md#120) | 120 · [X=style](observed/grades/07.md) · [X=base](observed/audit/07.md) |
| [D43](cases/design.md#d43) | [Да / Да](observed/base/07.md#118) | [Да / Да](observed/style/07.md#118) | 118 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D44](cases/design.md#d44) | [Да / Да](observed/base/07.md#114) | [Да / Да](observed/style/07.md#114) | 114 · [X=style](observed/grades/07.md) · [X=base](observed/audit/07.md) |
| [D45](cases/design.md#d45) | [Да / Да](observed/base/07.md#109) | [Да / Да](observed/style/07.md#109) | 109 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D46](cases/design.md#d46) | [Да / Да](observed/base/07.md#108) | [Да / Да](observed/style/07.md#108) | 108 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D47](archive/pre_edit/design.md#d47) (архив) · [сейчас](cases/design.md#d47) | [Часть / Часть](observed/base/07.md#112) | [Да / Да](observed/style/07.md#112) | 112 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [D48](archive/pre_edit/design.md#d48) (архив) · [сейчас](cases/design.md#d48) | [Часть / Часть](observed/base/07.md#115) | [Да / Да](observed/style/07.md#115) | 115 · [X=base](observed/grades/07.md) · [X=style](observed/audit/07.md) |
| [I01](cases/design.md#i01) | [Да / Да](observed/base/04.md#068) | [Да / Да](observed/style/04.md#068) | 068 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [I02](cases/design.md#i02) | [Часть / Часть](observed/base/04.md#072) | [Часть / Часть](observed/style/04.md#072) | 072 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [I03](cases/design.md#i03) | [Да / Да](observed/base/04.md#061) | [Да / Да](observed/style/04.md#061) | 061 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [I04](cases/design.md#i04) | [Да / Да](observed/base/04.md#073) | [Да / Да](observed/style/04.md#073) | 073 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [I05](archive/pre_edit/design.md#i05) (архив) · [сейчас](cases/design.md#i05) | [Да / Да](observed/base/04.md#071) | [Да / Да](observed/style/04.md#071) | 071 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [I06](cases/design.md#i06) | [Да / Да](observed/base/04.md#070) | [Да / Да](observed/style/04.md#070) | 070 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [I07](cases/design.md#i07) | [Да / Да](observed/base/04.md#056) | [Да / Да](observed/style/04.md#056) | 056 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [I08](cases/design.md#i08) | [Да / Да](observed/base/04.md#065) | [Да / Да](observed/style/04.md#065) | 065 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [G01](cases/go.md#g01) | [Да / Да](observed/base/08.md#129) | [Да / Да](observed/style/08.md#129) | 129 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G02](cases/go.md#g02) | [Да / Да](observed/base/08.md#126) | [Да / Да](observed/style/08.md#126) | 126 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G03](cases/go.md#g03) | [Да / Да](observed/base/08.md#122) | [Да / Да](observed/style/08.md#122) | 122 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G04](cases/go.md#g04) | [Да / Да](observed/base/08.md#132) | [Да / Да](observed/style/08.md#132) | 132 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G05](cases/go.md#g05) | [Часть / Часть](observed/base/08.md#135) | [Да / Да](observed/style/08.md#135) | 135 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G06](cases/go.md#g06) | [Да / Да](observed/base/08.md#136) | [Да / Да](observed/style/08.md#136) | 136 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G07](cases/go.md#g07) | [Часть / Часть](observed/base/08.md#133) | [Да / Да](observed/style/08.md#133) | 133 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G08](cases/go.md#g08) | [Да / Да](observed/base/08.md#125) | [Да / Да](observed/style/08.md#125) | 125 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G09](cases/go.md#g09) | [Да / Да](observed/base/08.md#131) | [Да / Да](observed/style/08.md#131) | 131 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G10](cases/go.md#g10) | [Да / Да](observed/base/08.md#127) | [Да / Да](observed/style/08.md#127) | 127 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G11](cases/go.md#g11) | [Да / Да](observed/base/08.md#123) | [Да / Да](observed/style/08.md#123) | 123 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G12](cases/go.md#g12) | [Часть / Часть](observed/base/08.md#137) | [Да / Да](observed/style/08.md#137) | 137 · [X=base](observed/grades/08.md) · [X=style](observed/audit/08.md) |
| [G13](cases/go.md#g13) | [Да / Да](observed/base/08.md#128) | [Да / Да](observed/style/08.md#128) | 128 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G14](cases/go.md#g14) | [Да / Да](observed/base/08.md#130) | [Да / Да](observed/style/08.md#130) | 130 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G15](cases/go.md#g15) | [Да / Да](observed/base/08.md#134) | [Да / Да](observed/style/08.md#134) | 134 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G16](cases/go.md#g16) | [Да / Да](observed/base/08.md#124) | [Да / Да](observed/style/08.md#124) | 124 · [X=style](observed/grades/08.md) · [X=base](observed/audit/08.md) |
| [G17](cases/go.md#g17) | [Часть / Часть](observed/base/09.md#143) | [Да / Да](observed/style/09.md#143) | 143 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G18](cases/go.md#g18) | [Да / Да](observed/base/09.md#147) | [Да / Да](observed/style/09.md#147) | 147 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G19](cases/go.md#g19) | [Да / Да](observed/base/09.md#141) | [Да / Да](observed/style/09.md#141) | 141 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G20](cases/go.md#g20) | [Да / Да](observed/base/09.md#138) | [Да / Да](observed/style/09.md#138) | 138 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G21](cases/go.md#g21) | [Да / Да](observed/base/09.md#145) | [Да / Да](observed/style/09.md#145) | 145 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G22](archive/pre_edit/go.md#g22) (архив) · [сейчас](cases/go.md#g22) | [Часть / Часть](observed/base/09.md#142) | [Да / Да](observed/style/09.md#142) | 142 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G23](cases/go.md#g23) | [Да / Да](observed/base/09.md#151) | [Да / Да](observed/style/09.md#151) | 151 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G24](cases/go.md#g24) | [Да / Да](observed/base/09.md#140) | [Да / Да](observed/style/09.md#140) | 140 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G25](cases/go.md#g25) | [Часть / Часть](observed/base/09.md#150) | [Да / Да](observed/style/09.md#150) | 150 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G26](cases/go.md#g26) | [Да / Да](observed/base/09.md#139) | [Да / Да](observed/style/09.md#139) | 139 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G27](cases/go.md#g27) | [Да / Да](observed/base/09.md#149) | [Да / Да](observed/style/09.md#149) | 149 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G28](cases/go.md#g28) | [Часть / Часть](observed/base/09.md#146) | [Да / Да](observed/style/09.md#146) | 146 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G29](cases/go.md#g29) | [Да / Да](observed/base/09.md#148) | [Да / Да](observed/style/09.md#148) | 148 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G30](archive/pre_edit/go.md#g30) (архив) · [сейчас](cases/go.md#g30) | [Часть / Часть](observed/base/09.md#153) | [Да / Да](observed/style/09.md#153) | 153 · [X=style](observed/grades/09.md) · [X=base](observed/audit/09.md) |
| [G31](cases/go.md#g31) | [Часть / Часть](observed/base/09.md#144) | [Да / Да](observed/style/09.md#144) | 144 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G32](cases/go.md#g32) | [Да / Да](observed/base/09.md#152) | [Да / Да](observed/style/09.md#152) | 152 · [X=base](observed/grades/09.md) · [X=style](observed/audit/09.md) |
| [G33](cases/go.md#g33) | [Да / Да](observed/base/10.md#156) | [Да / Да](observed/style/10.md#156) | 156 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [G34](cases/go.md#g34) | [Да / Да](observed/base/10.md#163) | [Да / Да](observed/style/10.md#163) | 163 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [G35](cases/go.md#g35) | [Да / Да](observed/base/10.md#161) | [Да / Да](observed/style/10.md#161) | 161 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [G36](cases/go.md#g36) | [Да / Да](observed/base/10.md#170) | [Да / Да](observed/style/10.md#170) | 170 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [G37](cases/go.md#g37) | [Да / Да](observed/base/10.md#166) | [Да / Да](observed/style/10.md#166) | 166 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [G38](cases/go.md#g38) | [Да / Да](observed/base/10.md#157) | [Да / Да](observed/style/10.md#157) | 157 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [G39](cases/go.md#g39) | [Да / Да](observed/base/10.md#162) | [Да / Да](observed/style/10.md#162) | 162 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [G40](cases/go.md#g40) | [Да / Да](observed/base/10.md#167) | [Да / Да](observed/style/10.md#167) | 167 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [G41](cases/go.md#g41) | [Да / Да](observed/base/10.md#169) | [Да / Да](observed/style/10.md#169) | 169 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [G42](cases/go.md#g42) | [Да / Да](observed/base/10.md#155) | [Да / Да](observed/style/10.md#155) | 155 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [G43](cases/go.md#g43) | [Да / Да](observed/base/10.md#159) | [Да / Да](observed/style/10.md#159) | 159 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [G44](cases/go.md#g44) | [Часть / Часть](observed/base/10.md#165) | [Да / Да](observed/style/10.md#165) | 165 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [G45](cases/go.md#g45) | [Да / Да](observed/base/10.md#168) | [Да / Да](observed/style/10.md#168) | 168 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [OG01](cases/go.md#ousterhout22) | [Часть / Часть](observed/base/10.md#164) | [Часть / Часть](observed/style/10.md#164) | 164 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [OG02](cases/go.md#ousterhout23) | [Да / Да](observed/base/10.md#158) | [Да / Да](observed/style/10.md#158) | 158 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [OG03](cases/go.md#ousterhout24) | [Да / Да](observed/base/10.md#160) | [Да / Да](observed/style/10.md#160) | 160 · [X=base](observed/grades/10.md) · [X=style](observed/audit/10.md) |
| [OG04](cases/go.md#ousterhout25) | [Да / Да](observed/base/10.md#154) | [Да / Да](observed/style/10.md#154) | 154 · [X=style](observed/grades/10.md) · [X=base](observed/audit/10.md) |
| [J01](cases/languages.md#ousterhout30) | [Да / Да](observed/base/03.md#041) | [Да / Да](observed/style/03.md#041) | 041 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [J02](cases/languages.md#ousterhout31) | [Да / Да](observed/base/03.md#049) | [Да / Да](observed/style/03.md#049) | 049 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [J03](cases/languages.md#ousterhout32) | [Да / Да](observed/base/03.md#054) | [Да / Да](observed/style/03.md#054) | 054 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [J04](cases/languages.md#ousterhout33) | [Да / Да](observed/base/03.md#046) | [Да / Да](observed/style/03.md#046) | 046 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [J05](cases/languages.md#ousterhout34) | [Да / Да](observed/base/03.md#042) | [Да / Да](observed/style/03.md#042) | 042 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [P01](cases/languages.md#p01) | [Да / Да](observed/base/03.md#047) | [Да / Да](observed/style/03.md#047) | 047 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [P02](archive/pre_edit/languages.md#p02) (архив) · [сейчас](cases/languages.md#p02) | [Да / Да](observed/base/03.md#055) | [Да / Да](observed/style/03.md#055) | 055 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [RS01](cases/languages.md#ousterhout35) | [Да / Да](observed/base/03.md#043) | [Да / Да](observed/style/03.md#043) | 043 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [RS02](cases/languages.md#ousterhout36) | [Да / Да](observed/base/03.md#051) | [Да / Да](observed/style/03.md#051) | 051 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [RS03](cases/languages.md#ousterhout37) | [Да / Да](observed/base/03.md#052) | [Да / Да](observed/style/03.md#052) | 052 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [RS04](cases/languages.md#ousterhout38) | [Да / Да](observed/base/03.md#045) | [Да / Да](observed/style/03.md#045) | 045 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [RS05](cases/languages.md#ousterhout39) | [Да / Да](observed/base/03.md#048) | [Да / Да](observed/style/03.md#048) | 048 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [RS06](cases/languages.md#ousterhout40) | [Да / Да](observed/base/03.md#044) | [Да / Да](observed/style/03.md#044) | 044 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [U01](cases/languages.md#ousterhout41) | [Да / Да](observed/base/03.md#053) | [Да / Да](observed/style/03.md#053) | 053 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [U02](cases/languages.md#ousterhout42) | [Да / Да](observed/base/03.md#040) | [Да / Да](observed/style/03.md#040) | 040 · [X=style](observed/grades/03.md) · [X=base](observed/audit/03.md) |
| [U03](cases/languages.md#ousterhout43) | [Да / Да](observed/base/03.md#050) | [Да / Да](observed/style/03.md#050) | 050 · [X=base](observed/grades/03.md) · [X=style](observed/audit/03.md) |
| [F01](archive/pre_edit/naming.md#f01) (архив) · [сейчас](cases/naming.md#d512) | [Часть / Часть](observed/base/04.md#069) | [Да / Да](observed/style/04.md#069) | 069 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [F02](cases/naming.md#f02) | [Да / Да](observed/base/04.md#057) | [Да / Да](observed/style/04.md#057) | 057 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [N01](cases/naming.md#n01) | [Да / Да](observed/base/04.md#062) | [Да / Да](observed/style/04.md#062) | 062 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [N02](cases/naming.md#n02) | [Да / Да](observed/base/04.md#058) | [Да / Да](observed/style/04.md#058) | 058 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [N03](cases/naming.md#n03) | [Да / Да](observed/base/04.md#060) | [Да / Да](observed/style/04.md#060) | 060 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [N04](cases/naming.md#n04) | [Да / Да](observed/base/04.md#066) | [Да / Да](observed/style/04.md#066) | 066 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [N05](archive/pre_edit/naming.md#n05) (архив) · [сейчас](cases/naming.md#n05) | [Часть / Часть](observed/base/04.md#064) | [Да / Да](observed/style/04.md#064) | 064 · [X=style](observed/grades/04.md) · [X=base](observed/audit/04.md) |
| [N06](cases/naming.md#n06) | [Да / Да](observed/base/04.md#067) | [Да / Да](observed/style/04.md#067) | 067 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [N07](cases/naming.md#n07) | [Да / Часть](observed/base/04.md#059) | [Да / Часть](observed/style/04.md#059) | 059 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [N08](cases/naming.md#n08) | [Да / Часть](observed/base/04.md#063) | [Да / Часть](observed/style/04.md#063) | 063 · [X=base](observed/grades/04.md) · [X=style](observed/audit/04.md) |
| [B01](cases/posd.md#ousterhout01) | [Да / Да](observed/base/01.md#007) | [Да / Да](observed/style/01.md#007) | 007 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [B02](archive/pre_edit/posd.md#b02) (архив) · [сейчас](cases/posd.md#ousterhout02) | [Да / Да](observed/base/01.md#016) | [Да / Да](observed/style/01.md#016) | 016 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [B03](cases/posd.md#ousterhout03) | [Да / Да](observed/base/01.md#008) | [Да / Да](observed/style/01.md#008) | 008 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [B04](cases/posd.md#ousterhout04) | [Да / Да](observed/base/01.md#006) | [Да / Да](observed/style/01.md#006) | 006 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [B05](archive/pre_edit/posd.md#b05) (архив) · [сейчас](cases/posd.md#ousterhout05) | [Да / Да](observed/base/01.md#003) | [Да / Да](observed/style/01.md#003) | 003 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [B06](cases/posd.md#ousterhout06) | [Да / Да](observed/base/01.md#019) | [Да / Да](observed/style/01.md#019) | 019 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [E01](cases/posd.md#ousterhout11) | [Да / Да](observed/base/01.md#014) | [Да / Да](observed/style/01.md#014) | 014 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [E02](cases/posd.md#ousterhout12) | [Да / Да](observed/base/01.md#001) | [Да / Да](observed/style/01.md#001) | 001 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [E03](cases/posd.md#ousterhout13) | [Да / Да](observed/base/01.md#010) | [Да / Да](observed/style/01.md#010) | 010 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [E04](cases/posd.md#ousterhout14) | [Да / Да](observed/base/01.md#005) | [Да / Да](observed/style/01.md#005) | 005 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [E05](cases/posd.md#ousterhout15) | [Часть / Часть](observed/base/01.md#015) | [Часть / Часть](observed/style/01.md#015) | 015 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [E06](cases/posd.md#ousterhout16) | [Да / Да](observed/base/01.md#012) | [Да / Да](observed/style/01.md#012) | 012 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [L01](cases/posd.md#ousterhout17) | [Да / Да](observed/base/01.md#002) | [Да / Да](observed/style/01.md#002) | 002 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [L02](cases/posd.md#ousterhout18) | [Да / Да](observed/base/01.md#021) | [Да / Да](observed/style/01.md#021) | 021 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [L03](cases/posd.md#ousterhout19) | [Да / Да](observed/base/01.md#018) | [Да / Да](observed/style/01.md#018) | 018 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [L04](cases/posd.md#ousterhout20) | [Да / Да](observed/base/01.md#020) | [Да / Да](observed/style/01.md#020) | 020 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [L05](cases/posd.md#ousterhout21) | [Часть / Часть](observed/base/01.md#011) | [Да / Да](observed/style/01.md#011) | 011 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
| [O01](archive/pre_edit/posd.md#o01) (архив) · [сейчас](cases/posd.md#ousterhout07) | [Да / Да](observed/base/01.md#009) | [Да / Да](observed/style/01.md#009) | 009 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [O02](cases/posd.md#ousterhout08) | [Да / Да](observed/base/01.md#017) | [Да / Да](observed/style/01.md#017) | 017 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [O03](cases/posd.md#ousterhout09) | [Да / Да](observed/base/01.md#013) | [Да / Да](observed/style/01.md#013) | 013 · [X=style](observed/grades/01.md) · [X=base](observed/audit/01.md) |
| [O04](archive/posd.md#o04) (архив) · [сейчас](cases/posd.md#ousterhout10) | [Да / Да](observed/base/01.md#004) | [Часть / Часть](observed/style/01.md#004) | 004 · [X=base](observed/grades/01.md) · [X=style](observed/audit/01.md) |
